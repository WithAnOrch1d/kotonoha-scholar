import ipaddress
import re
import socket
import ssl
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from io import BytesIO
from typing import Any, cast
from urllib.parse import urljoin, urlsplit, urlunsplit
from uuid import UUID

import httpcore
import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from kotonoha_api.db.models import DownloadCandidate, LiteratureRecord, ResearchProject
from kotonoha_api.db.types import utc_now
from kotonoha_api.domain.enums import ArtifactRole, DownloadStatus
from kotonoha_api.domain.errors import (
    ExternalActionConflictError,
    ResourceNotFoundError,
    UnsafeExternalResourceError,
)
from kotonoha_api.storage.artifact_store import ArtifactStore
from kotonoha_api.uploads import DocumentUploadService, IngestedDocument
from kotonoha_api.workflows.integrity import IntegritySigner, sha256_json

Resolver = Callable[[str, int], tuple[str, ...]]
PDF_MEDIA_TYPES = {"application/pdf", "application/octet-stream", "binary/octet-stream"}
OPEN_LICENSE_PATTERN = re.compile(
    r"^(?:cc-(?:by|by-sa|by-nd|by-nc|by-nc-sa|by-nc-nd)(?:-[1-4]\.0)?|cc0(?:-1\.0)?|public-domain)$",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class DownloadedPdf:
    content: bytes
    resolved_url: str
    media_type: str


@dataclass(frozen=True, slots=True)
class DownloadExecutionResult:
    candidate: DownloadCandidate
    ingested: IngestedDocument | None


class PublicAddressNetworkBackend(httpcore.SyncBackend):
    """Resolve once, validate, and connect to the exact vetted address."""

    def __init__(
        self,
        resolver: Resolver,
        *,
        delegate: httpcore.SyncBackend | None = None,
    ) -> None:
        self._resolver = resolver
        self._delegate = delegate or httpcore.SyncBackend()

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.NetworkStream:
        addresses = _validated_public_addresses(self._resolver(host, port))
        last_error: httpcore.ConnectError | httpcore.ConnectTimeout | None = None
        for address in addresses:
            try:
                return self._delegate.connect_tcp(
                    address,
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as error:
                last_error = error
        if last_error is not None:
            raise last_error
        raise UnsafeExternalResourceError("download hostname has no usable public address")


class _CoreResponseStream(httpx.SyncByteStream):
    def __init__(self, stream: Iterable[bytes]) -> None:
        self._stream = stream

    def __iter__(self) -> Iterator[bytes]:
        try:
            yield from self._stream
        except httpcore.TimeoutException as error:
            raise httpx.TimeoutException(str(error)) from error
        except httpcore.NetworkError as error:
            raise httpx.NetworkError(str(error)) from error
        except httpcore.ProtocolError as error:
            raise httpx.ProtocolError(str(error)) from error

    def close(self) -> None:
        close = getattr(self._stream, "close", None)
        if close is not None:
            close()


class PublicAddressTransport(httpx.BaseTransport):
    def __init__(self, resolver: Resolver) -> None:
        self._pool = httpcore.ConnectionPool(
            ssl_context=ssl.create_default_context(),
            max_connections=10,
            max_keepalive_connections=0,
            http1=True,
            http2=False,
            network_backend=PublicAddressNetworkBackend(resolver),
        )

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if not isinstance(request.stream, httpx.SyncByteStream):
            raise TypeError("safe PDF transport requires a synchronous request stream")
        core_request = httpcore.Request(
            method=request.method,
            url=httpcore.URL(
                scheme=request.url.raw_scheme,
                host=request.url.raw_host,
                port=request.url.port,
                target=request.url.raw_path,
            ),
            headers=request.headers.raw,
            content=request.stream,
            extensions=request.extensions,
        )
        try:
            response = self._pool.handle_request(core_request)
        except httpcore.TimeoutException as error:
            raise httpx.TimeoutException(str(error), request=request) from error
        except httpcore.NetworkError as error:
            raise httpx.NetworkError(str(error), request=request) from error
        except httpcore.ProtocolError as error:
            raise httpx.ProtocolError(str(error), request=request) from error
        return httpx.Response(
            status_code=response.status,
            headers=response.headers,
            stream=_CoreResponseStream(cast(Iterable[bytes], response.stream)),
            extensions=response.extensions,
        )

    def close(self) -> None:
        self._pool.close()


class SafePdfDownloader:
    def __init__(
        self,
        *,
        timeout_seconds: float,
        connect_timeout_seconds: float,
        max_bytes: int,
        max_redirects: int,
        transport: httpx.BaseTransport | None = None,
        resolver: Resolver | None = None,
    ) -> None:
        self.max_bytes = max_bytes
        self.max_redirects = max_redirects
        safe_resolver = resolver or _resolve_public_addresses
        if transport is None:
            transport = PublicAddressTransport(safe_resolver)
            self._preflight_resolver: Resolver | None = None
        else:
            # Mock/custom transports do not use our network backend, so retain a
            # preflight check for deterministic tests and explicitly trusted adapters.
            self._preflight_resolver = safe_resolver
        self._client = httpx.Client(
            transport=transport,
            timeout=httpx.Timeout(timeout_seconds, connect=connect_timeout_seconds),
            follow_redirects=False,
            headers={
                "User-Agent": "Kotonoha-Scholar/0.1 (open-access PDF fetcher)",
                "Accept": "application/pdf,application/octet-stream;q=0.5",
            },
        )

    def download(self, source_url: str) -> DownloadedPdf:
        current = _validate_https_url(source_url)
        for redirect_count in range(self.max_redirects + 1):
            parts = urlsplit(current)
            hostname = parts.hostname
            if hostname is None:
                raise UnsafeExternalResourceError("download URL has no hostname")
            if self._preflight_resolver is not None:
                _validated_public_addresses(self._preflight_resolver(hostname, parts.port or 443))
            try:
                with self._client.stream("GET", current) as response:
                    if response.status_code in {301, 302, 303, 307, 308}:
                        if redirect_count >= self.max_redirects:
                            raise UnsafeExternalResourceError("download exceeded redirect limit")
                        location = response.headers.get("location")
                        if not location:
                            raise UnsafeExternalResourceError("download redirect has no location")
                        current = _validate_https_url(urljoin(current, location))
                        continue
                    response.raise_for_status()
                    media_type = response.headers.get("content-type", "").split(";", 1)[0].lower()
                    if media_type not in PDF_MEDIA_TYPES:
                        raise UnsafeExternalResourceError(
                            "download response is not a permitted PDF media type: "
                            f"{media_type or 'missing'}"
                        )
                    declared_size = response.headers.get("content-length")
                    if declared_size is not None:
                        try:
                            if int(declared_size) > self.max_bytes:
                                raise UnsafeExternalResourceError(
                                    "download exceeds configured byte limit"
                                )
                        except ValueError as error:
                            raise UnsafeExternalResourceError(
                                "download has an invalid Content-Length"
                            ) from error
                    chunks: list[bytes] = []
                    byte_size = 0
                    prefix = b""
                    for chunk in response.iter_bytes():
                        byte_size += len(chunk)
                        if byte_size > self.max_bytes:
                            raise UnsafeExternalResourceError(
                                "download exceeds configured byte limit"
                            )
                        if len(prefix) < 1024:
                            prefix += chunk[: 1024 - len(prefix)]
                        chunks.append(chunk)
                    content = b"".join(chunks)
                    if not content or b"%PDF-" not in prefix:
                        raise UnsafeExternalResourceError(
                            "downloaded bytes do not have a PDF signature"
                        )
                    return DownloadedPdf(content, current, "application/pdf")
            except httpx.HTTPError as error:
                raise UnsafeExternalResourceError(f"PDF download failed: {error}") from error
        raise UnsafeExternalResourceError("download exceeded redirect limit")

    def close(self) -> None:
        self._client.close()


class OpenAccessDownloadService:
    def __init__(
        self,
        session: Session,
        *,
        signer: IntegritySigner,
        downloader: SafePdfDownloader,
        artifact_store: ArtifactStore,
        max_bytes: int,
    ) -> None:
        self.session = session
        self.signer = signer
        self.downloader = downloader
        self.artifact_store = artifact_store
        self.max_bytes = max_bytes

    def preview(
        self,
        *,
        owner_id: UUID,
        project_id: UUID,
        literature_record_id: UUID,
        source_url: str,
    ) -> DownloadCandidate:
        record = self._get_record(owner_id, project_id, literature_record_id)
        normalized_url = _validate_https_url(source_url)
        license_value = _license_for_pdf_url(record.open_access, normalized_url)
        if license_value is None or not OPEN_LICENSE_PATTERN.fullmatch(license_value):
            raise UnsafeExternalResourceError("PDF location has no explicit supported open license")
        manifest = {
            "project_id": str(project_id),
            "literature_record_id": str(record.id),
            "literature_content_sha256": record.content_sha256,
            "source_url": normalized_url,
            "license": license_value.lower(),
        }
        candidate = DownloadCandidate(
            project_id=project_id,
            literature_record_id=record.id,
            source_url=normalized_url,
            license=license_value.lower(),
            payload_sha256=sha256_json(manifest),
            payload_hmac=self.signer.sign(manifest),
            status=DownloadStatus.PREVIEWED,
        )
        self.session.add(candidate)
        self.session.flush()
        return candidate

    def execute(
        self,
        *,
        owner_id: UUID,
        project_id: UUID,
        candidate_id: UUID,
        payload_sha256: str,
    ) -> DownloadExecutionResult:
        candidate = self._get_candidate(owner_id, project_id, candidate_id)
        record = self._get_record(owner_id, project_id, candidate.literature_record_id)
        manifest = {
            "project_id": str(project_id),
            "literature_record_id": str(record.id),
            "literature_content_sha256": record.content_sha256,
            "source_url": candidate.source_url,
            "license": candidate.license,
        }
        if payload_sha256 != candidate.payload_sha256:
            raise ExternalActionConflictError("download confirmation payload hash does not match")
        if sha256_json(manifest) != candidate.payload_sha256:
            raise ExternalActionConflictError("download source metadata changed after preview")
        if not self.signer.verify(manifest, candidate.payload_hmac):
            raise ExternalActionConflictError("download preview failed its integrity check")
        if candidate.status is DownloadStatus.SUCCEEDED:
            return DownloadExecutionResult(candidate, None)
        if candidate.status is not DownloadStatus.PREVIEWED:
            raise ExternalActionConflictError(f"download cannot run from {candidate.status.value}")
        try:
            downloaded = self.downloader.download(candidate.source_url)
        except Exception as error:
            candidate.status = DownloadStatus.FAILED
            candidate.error_code = type(error).__name__
            candidate.error_message = str(error)[:300]
            candidate.finished_at = utc_now()
            self.session.flush()
            return DownloadExecutionResult(candidate, None)
        try:
            filename = f"{_safe_filename(record.title)}.pdf"
            with self.session.begin_nested():
                ingested = DocumentUploadService(
                    self.artifact_store,
                    max_bytes=self.max_bytes,
                ).ingest(
                    session=self.session,
                    owner_id=owner_id,
                    project_id=project_id,
                    stream=BytesIO(downloaded.content),
                    filename=filename,
                    role=ArtifactRole.REFERENCE,
                    title=record.title,
                    language_code=record.language_code,
                )
                candidate.status = DownloadStatus.SUCCEEDED
                candidate.resolved_url = downloaded.resolved_url
                candidate.media_type = downloaded.media_type
                candidate.byte_size = len(downloaded.content)
                candidate.artifact_id = ingested.artifact.id
                candidate.document_version_id = ingested.version.id
                candidate.finished_at = utc_now()
                self.session.flush()
            return DownloadExecutionResult(candidate, ingested)
        except Exception as error:
            candidate.status = DownloadStatus.FAILED
            candidate.error_code = type(error).__name__
            candidate.error_message = str(error)[:300]
            candidate.finished_at = utc_now()
            self.session.flush()
            return DownloadExecutionResult(candidate, None)

    def get(self, *, owner_id: UUID, project_id: UUID, candidate_id: UUID) -> DownloadCandidate:
        return self._get_candidate(owner_id, project_id, candidate_id)

    def _get_record(self, owner_id: UUID, project_id: UUID, record_id: UUID) -> LiteratureRecord:
        project = self.session.scalar(
            select(ResearchProject).where(
                ResearchProject.id == project_id,
                ResearchProject.owner_id == owner_id,
            )
        )
        if project is None:
            raise ResourceNotFoundError("project not found")
        record = self.session.scalar(
            select(LiteratureRecord).where(
                LiteratureRecord.project_id == project_id,
                LiteratureRecord.id == record_id,
            )
        )
        if record is None:
            raise ResourceNotFoundError("literature record not found")
        return record

    def _get_candidate(
        self, owner_id: UUID, project_id: UUID, candidate_id: UUID
    ) -> DownloadCandidate:
        project = self.session.scalar(
            select(ResearchProject).where(
                ResearchProject.id == project_id,
                ResearchProject.owner_id == owner_id,
            )
        )
        if project is None:
            raise ResourceNotFoundError("project not found")
        candidate = self.session.scalar(
            select(DownloadCandidate).where(
                DownloadCandidate.project_id == project_id,
                DownloadCandidate.id == candidate_id,
            )
        )
        if candidate is None:
            raise ResourceNotFoundError("download candidate not found")
        return candidate


def _validate_https_url(value: str) -> str:
    parts = urlsplit(value.strip())
    if (
        parts.scheme.lower() != "https"
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.port not in {None, 443}
    ):
        raise UnsafeExternalResourceError(
            "external download URL must use credential-free HTTPS on port 443"
        )
    try:
        parsed_ip = ipaddress.ip_address(parts.hostname)
    except ValueError:
        parsed_ip = None
    if parsed_ip is not None and not parsed_ip.is_global:
        raise UnsafeExternalResourceError("download URL resolves to a non-public address")
    return urlunsplit(("https", parts.netloc.lower(), parts.path or "/", parts.query, ""))


def _resolve_public_addresses(hostname: str, port: int) -> tuple[str, ...]:
    try:
        addresses = tuple(
            sorted(
                {
                    str(item[4][0])
                    for item in socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
                }
            )
        )
    except socket.gaierror as error:
        raise UnsafeExternalResourceError("download hostname cannot be resolved") from error
    return _validated_public_addresses(addresses)


def _validated_public_addresses(addresses: tuple[str, ...]) -> tuple[str, ...]:
    if not addresses:
        raise UnsafeExternalResourceError("download hostname has no address")
    for value in addresses:
        try:
            address = ipaddress.ip_address(value)
        except ValueError as error:
            raise UnsafeExternalResourceError(
                "download hostname resolved to an invalid address"
            ) from error
        if not address.is_global:
            raise UnsafeExternalResourceError("download hostname resolves to a non-public address")
    return addresses


def _license_for_pdf_url(open_access: object, expected_url: str) -> str | None:
    def walk(value: object, inherited_license: str | None = None) -> str | None:
        if isinstance(value, dict):
            own_license = value.get("license")
            license_value = (
                own_license.strip() if isinstance(own_license, str) else inherited_license
            )
            for key in ("pdf_url", "url_for_pdf"):
                candidate = value.get(key)
                if isinstance(candidate, str):
                    try:
                        if _validate_https_url(candidate) == expected_url:
                            return license_value
                    except UnsafeExternalResourceError:
                        continue
            for nested in value.values():
                found = walk(nested, license_value)
                if found is not None:
                    return found
        elif isinstance(value, list):
            for nested in value:
                found = walk(nested, inherited_license)
                if found is not None:
                    return found
        return None

    return walk(open_access)


def _safe_filename(value: str) -> str:
    normalized = re.sub(r"[\\/:*?\"<>|\x00-\x1f\x7f]", "_", value).strip(" .")
    return (normalized or "open-access-reference")[:200]
