"""Two disjoint object stores. Callers must authorise before opening a stream."""
import hashlib
import os
import re
import tempfile
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import UUID

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured


def validate_store():
    if settings.PI4_STORAGE == "local":
        a, b = [Path(p).resolve() for p in (settings.PI4_PRIVATE_DOCUMENT_ROOT, settings.PI4_SITE_ROOT)]
        if a.is_relative_to(b) or b.is_relative_to(a):
            raise ImproperlyConfigured("Os diretórios de documentos e website devem ser independentes.")
    elif settings.PI4_STORAGE == "r2":
        buckets = [settings.PI4_R2[area]["bucket"] for area in ("private", "site")]
        if settings.PI4_DB_TARGET == "staging":
            if not settings.PI4_R2_ENDPOINT.endswith(".eu.r2.cloudflarestorage.com"):
                raise ImproperlyConfigured("PI4_R2_ENDPOINT exige a jurisdição EU em staging.")
            if settings.PI4_R2["private"]["secret"] == settings.PI4_R2["site"]["secret"]:
                raise ImproperlyConfigured("Staging exige credenciais R2 independentes para cada bucket.")
        if (not re.fullmatch(r"https://[a-f0-9]{32}(?:\.eu)?\.r2\.cloudflarestorage\.com", settings.PI4_R2_ENDPOINT)
                or len(set(buckets)) != 2 or any(not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", b) for b in buckets)
                or any(not all(cfg.values()) for cfg in settings.PI4_R2.values())
                or settings.PI4_R2["private"]["key"] == settings.PI4_R2["site"]["key"]):
            raise ImproperlyConfigured("R2 exige um endpoint HTTPS e buckets e chaves distintos.")
    else:
        raise ImproperlyConfigured("PI4_STORAGE inválido.")


@contextmanager
def remote_errors():
    from botocore.exceptions import BotoCoreError, ClientError
    try:
        yield
    except (BotoCoreError, ClientError) as exc:
        raise OSError("Armazenamento remoto indisponível.") from exc


class ObjectStore:
    def __init__(self, area):
        validate_store()
        if area not in ("private", "site"):
            raise ValueError("Invalid storage area")
        self.remote = settings.PI4_STORAGE == "r2"
        if not self.remote:
            self.root = Path(settings.PI4_PRIVATE_DOCUMENT_ROOT if area == "private"
                             else settings.PI4_SITE_ROOT).resolve()
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
            return
        import boto3
        from botocore.config import Config
        cfg = settings.PI4_R2[area]
        self.bucket = cfg["bucket"]
        with remote_errors():
            self.client = boto3.client(
                "s3", endpoint_url=settings.PI4_R2_ENDPOINT, region_name="auto",
                aws_access_key_id=cfg["key"], aws_secret_access_key=cfg["secret"],
                config=Config(signature_version="s3v4", connect_timeout=5, read_timeout=20,
                              retries={"total_max_attempts": 2}, request_checksum_calculation="when_required"),
            )

    @staticmethod
    def key(pk):
        if not isinstance(pk, UUID):
            raise ValueError("UUID required")
        return pk.hex

    def put(self, pk, stream, size, digest, mime):
        key = self.key(pk)
        stream.seek(0)
        if self.remote:
            with remote_errors():
                self.client.put_object(Bucket=self.bucket, Key=key, Body=stream, ContentType=mime,
                                       ContentLength=size, Metadata={"sha256": digest}, IfNoneMatch="*")
            return
        # A new name is never visible to the API before the SQL commit.
        path = self.root / key
        with path.open("xb") as target:
            try:
                while chunk := stream.read(1024 * 256):
                    target.write(chunk)
            except OSError:
                target.close()
                path.unlink(missing_ok=True)
                raise

    def verified(self, pk, size, digest):
        key = self.key(pk)
        if not self.remote:
            path = self.root / key
            if path.is_symlink() or path.resolve(strict=True).parent != self.root or not path.is_file():
                raise OSError("Invalid object")
            stream = path.open("rb")
            try:
                if os.fstat(stream.fileno()).st_size != size or hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                    raise OSError("Invalid object")
                stream.seek(0)
                return stream
            except Exception:
                stream.close()
                raise
        # Do not expose a URL, response body or even a prefix before verification.
        stream = tempfile.SpooledTemporaryFile(max_size=1024 * 1024)
        try:
            with remote_errors():
                obj = self.client.get_object(Bucket=self.bucket, Key=key)
                sha = hashlib.sha256()
                with closing(obj["Body"]) as source:
                    if obj.get("ContentLength") != size:
                        raise OSError("Invalid size")
                    # Check the upload metadata against SQL, then hash the actual bytes.
                    if obj.get("Metadata", {}).get("sha256") != digest:
                        raise OSError("Invalid checksum metadata")
                    while chunk := source.read(1024 * 256):
                        if stream.tell() + len(chunk) > size:
                            raise OSError("Invalid size")
                        sha.update(chunk)
                        stream.write(chunk)
                if stream.tell() != size or sha.hexdigest() != digest:
                    raise OSError("Invalid object")
                stream.seek(0)
                return stream
        except Exception:
            stream.close()
            raise

    def older_than(self, cutoff):
        if self.remote:
            with remote_errors():
                for page in self.client.get_paginator("list_objects_v2").paginate(Bucket=self.bucket):
                    for row in page.get("Contents", []):
                        if re.fullmatch("[0-9a-f]{32}", row["Key"]) and row["LastModified"].timestamp() < cutoff:
                            yield UUID(row["Key"])
        else:
            for entry in self.root.iterdir():
                if (re.fullmatch("[0-9a-f]{32}", entry.name) and not entry.is_symlink()
                        and entry.is_file() and entry.stat().st_mtime < cutoff):
                    yield UUID(entry.name)

    def discard(self, pk):
        key = self.key(pk)
        if self.remote:
            with remote_errors():
                self.client.delete_object(Bucket=self.bucket, Key=key)
        else:
            (self.root / key).unlink(missing_ok=True)
