"""CMS uploads live behind publication checks, even on object storage."""
import hashlib
import io
import json
import struct
from pathlib import Path
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.http import FileResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe
from rest_framework.exceptions import AuthenticationFailed

from apps.core.storage import ObjectStore
from .core_http import Problem, actor_for, allow, endpoint, failure, found, ok, require
from .site import PUBLIC_PREFIX, public_content, published_urls

LIMIT = 4 * 1024 * 1024
FORMATS = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".webp": "WEBP"}


def raster(data, fmt):
    from PIL import Image, ImageOps

    try:
        with Image.open(io.BytesIO(data), formats=[fmt]) as image:
            require(image.width * image.height <= 12000000 and not getattr(image, "is_animated", False))
            clean = ImageOps.exif_transpose(image).convert(
                "RGBA" if fmt != "JPEG" and ("A" in image.getbands() or "transparency" in image.info) else "RGB")
            clean.info.clear()
            out = io.BytesIO()
            clean.save(out, format=fmt)
            return out.getvalue()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise Problem() from None


def mp4(data):
    # Require a non-fragmented, self-contained ISO BMFF video container.
    offset, boxes = 0, set()
    while offset < len(data):
        require(offset + 8 <= len(data))
        size, kind = struct.unpack_from(">I4s", data, offset)
        require(8 < size <= len(data) - offset)
        if offset == 0:
            require(kind == b"ftyp" and data[8:12] in (b"isom", b"iso2", b"mp41", b"mp42", b"avc1"))
        require(kind in (b"ftyp", b"free", b"skip", b"wide", b"moov", b"mdat"))
        if kind == b"moov":
            movie = data[offset + 8:offset + size]
            require(all(tag in movie for tag in (b"mvhd", b"trak", b"vide", b"stsd")))
        boxes.add(kind)
        offset += size
    require({b"moov", b"mdat"} <= boxes)


def glb(data):
    require(len(data) >= 32)
    magic, version, length, size, kind = struct.unpack_from("<4sIII4s", data)
    require(magic == b"glTF" and version == 2 and length == len(data) and kind == b"JSON")
    end = 20 + size
    require(size % 4 == 0 and end + 8 < length)
    binary, tag = struct.unpack_from("<I4s", data, end)
    require(tag == b"BIN\x00" and binary == length - end - 8 and binary % 4 == 0)

    def embedded(obj):
        require("uri" not in obj and "extensions" not in obj)
        return obj

    try:
        model = json.loads(data[20:end].decode("utf-8"), object_hook=embedded)
        require(model["asset"]["version"] == "2.0" and isinstance(model["meshes"], list) and model["meshes"])
        require(len(model["buffers"]) == 1 and 0 <= binary - model["buffers"][0]["byteLength"] < 4)
    except (ValueError, KeyError, TypeError, RecursionError, IndexError):
        raise Problem() from None


def prepare(upload):
    if upload.size > LIMIT:
        raise Problem(413, "BODY_TOO_LARGE", "O máximo é 4 MiB.")
    data = upload.read(LIMIT + 1)
    require(0 < len(data) <= LIMIT)
    suffix = Path(upload.name).suffix.lower()
    if suffix in FORMATS:
        data = raster(data, FORMATS[suffix])
        mime = "image/" + FORMATS[suffix].lower()
    elif suffix == ".mp4":
        mp4(data)
        mime = "video/mp4"
    elif suffix == ".glb":
        glb(data)
        mime = "model/gltf-binary"
    else:
        raise Problem()
    require(len(data) <= LIMIT)
    return data, mime


@never_cache
@require_POST
def upload(request):
    try:
        with transaction.atomic():
            actor = actor_for(request)
            allow(actor.admin)
            require(request.content_type == "multipart/form-data" and not request.POST
                    and set(request.FILES) == {"file"} and len(request.FILES.getlist("file")) == 1)
            data, mime = prepare(request.FILES["file"])
            pk, digest = uuid4(), hashlib.sha256(data).hexdigest()
            with connection.cursor() as cursor:
                cursor.execute("""INSERT INTO pi4.site_media(id,author_id,media_type,size_bytes,sha256)
                                  VALUES (%s,%s,%s,%s,%s)""", [pk, actor.id, mime, len(data), digest])
            ObjectStore("site").put(pk, io.BytesIO(data), len(data), digest, mime)
        return ok({"url": PUBLIC_PREFIX + str(pk), "kind": mime.split("/")[0]}, 201)
    except Problem as exc:
        return failure(exc.status, exc.code, exc.message)
    except AuthenticationFailed:
        return failure(401, "UNAUTHENTICATED", "Sessão inválida ou expirada.")
    except (DatabaseError, OSError):
        return failure(503, "UNAVAILABLE", "Não foi possível guardar o ficheiro.")


def deliver(cursor, pk):
    cursor.execute("SELECT media_type,size_bytes,sha256 FROM pi4.site_media WHERE id=%s", [pk])
    mime, size, digest = found(cursor.fetchone())
    try:
        stream = ObjectStore("site").verified(pk, size, digest)
    except OSError:
        raise Problem(503, "UNAVAILABLE", "Ficheiro indisponível.") from None
    response = FileResponse(stream, content_type=mime)
    response["Content-Security-Policy"] = "default-src 'none'; sandbox"
    response["Cross-Origin-Resource-Policy"] = "same-origin"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@endpoint("GET")
def preview(request, actor, body, pk):
    allow(actor.admin)
    with connection.cursor() as cursor:
        return deliver(cursor, pk)


@require_safe
@never_cache
def public_media(request, pk):
    try:
        with connection.cursor() as cursor:
            if PUBLIC_PREFIX + str(pk) not in published_urls(public_content(cursor)):
                return failure(404, "NOT_FOUND", "Ficheiro não encontrado.")
            return deliver(cursor, pk)
    except Problem as exc:
        return failure(exc.status, exc.code, exc.message)
    except DatabaseError:
        return failure(503, "UNAVAILABLE", "Ficheiro indisponível.")
