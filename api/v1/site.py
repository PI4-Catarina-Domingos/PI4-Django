"""Editorial contract. Only the most recent publish event is public."""
import json
import re
from uuid import UUID
from urllib.parse import urlsplit

from django.core.exceptions import ValidationError
from django.core.validators import URLValidator, validate_email
from django.db import DatabaseError, connection
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from .core_http import Problem, allow, endpoint, failure, fields, found, ok, require

KINDS = {"home", "about", "services", "portfolio", "materials", "process",
         "team", "contacts", "location", "hours", "social"}
PUBLIC_PREFIX = "/api/v1/public/media/"
https = URLValidator(schemes=["https"])


def text(value, maximum=160, required=False):
    require(isinstance(value, str) and len(value) <= maximum and (not required or value.strip()))
    require(not re.search(r"[<>\x00-\x08\x0b-\x1f\x7f\ud800-\udfff]", value))


def link(value):
    text(value, 1024)
    if not value:
        return
    require(not re.search(r"[\s\\]|%0[ad]", value, re.I))
    try:
        if value.startswith("mailto:"):
            validate_email(value[7:])
            require("?" not in value)
        elif value.startswith("tel:"):
            require(re.fullmatch(r"tel:\+?[0-9()-]{3,30}", value))
        else:
            require(value.startswith("https://") and urlsplit(value).username is None)
            https(value)
    except (ValueError, ValidationError):
        raise Problem() from None


def media_id(value):
    text(value)
    require(value.startswith(PUBLIC_PREFIX))
    try:
        pk = UUID(value[len(PUBLIC_PREFIX):])
    except ValueError:
        raise Problem() from None
    require(value == PUBLIC_PREFIX + str(pk))
    return pk


def exact(value, *names):
    fields(value, names, names)


def validate_content(doc):
    exact(doc, "name", "seoTitle", "seoDescription", "logo", "sections")
    text(doc["name"], required=True)
    text(doc["seoTitle"])
    text(doc["seoDescription"], 320)
    text(doc["logo"])
    refs = {}
    if doc["logo"]:
        refs[media_id(doc["logo"])] = "image"
    require(isinstance(doc["sections"], list) and len(doc["sections"]) <= 20)
    for section in doc["sections"]:
        exact(section, "kind", "title", "text", "visible", "items")
        text(section["kind"])
        require(section["kind"] in KINDS and type(section["visible"]) is bool)
        text(section["title"], required=True)
        text(section["text"], 3000)
        require(isinstance(section["items"], list) and len(section["items"]) <= 40)
        for item in section["items"]:
            exact(item, "title", "text", "link", "alt", "media", "mediaKind")
            text(item["title"], required=True)
            text(item["text"], 3000)
            text(item["alt"])
            link(item["link"])
            text(item["media"])
            kind = item["mediaKind"]
            require(kind in ("image", "video", "model"))
            if item["media"]:
                pk = media_id(item["media"])
                require(refs.setdefault(pk, kind) == kind)
    return refs


def public_content(cursor):
    cursor.execute("""SELECT content::text FROM pi4.site_revisions
                      WHERE action='publish' ORDER BY version DESC LIMIT 1""")
    row = cursor.fetchone()
    if not row:
        return None
    doc = json.loads(row[0])
    doc["sections"] = [s for s in doc["sections"] if s["visible"]]
    return doc


def published_urls(doc):
    if not doc:
        return set()
    return {doc["logo"]} | {item["media"] for s in doc["sections"] for item in s["items"]}


@require_safe
@never_cache
def public_site(request):
    try:
        with connection.cursor() as cursor:
            return ok(public_content(cursor))
    except DatabaseError:
        return failure(503, "UNAVAILABLE", "Website indisponível.")


def snapshot(cursor, version):
    require(type(version) is int and 0 < version <= 2147483647)
    cursor.execute("SELECT content::text FROM pi4.site_revisions WHERE version=%s", [version])
    return json.loads(found(cursor.fetchone())[0])


@endpoint("GET")
def revision(request, actor, body, version):
    allow(actor.admin)
    with connection.cursor() as cursor:
        return ok(snapshot(cursor, version))


def history(cursor):
    cursor.execute("""SELECT version, action, created_at, author_id
                      FROM pi4.site_revisions ORDER BY version DESC""")
    rows = [{"version": v, "action": a, "createdAt": t.isoformat(), "authorId": str(user)}
            for v, a, t, user in cursor]
    version = rows[0]["version"] if rows else 0
    return ok({"history": rows, "version": version,
               "publishedVersion": next((r["version"] for r in rows if r["action"] == "publish"), None),
               "content": snapshot(cursor, version) if version else None})


@endpoint("GET", "POST")
def editor(request, actor, body):
    allow(actor.admin)
    with connection.cursor() as cursor:
        if request.method == "GET":
            return history(cursor)
        action = body.get("action")
        require(action in ("save", "restore", "publish"))
        extra = {"save": ("content",), "restore": ("sourceVersion",), "publish": ()}
        exact(body, "version", "action", *extra[action])
        version = body["version"]
        require(type(version) is int and version >= 0)
        # Also serialises the first save, when there is no row to lock yet.
        cursor.execute("SELECT pg_advisory_xact_lock(412026,14)")
        cursor.execute("SELECT coalesce(max(version),0) FROM pi4.site_revisions")
        if cursor.fetchone()[0] != version:
            raise Problem(409, "CONFLICT", "Outra pessoa alterou o website. Recarregue antes de gravar.")
        source = None
        if action == "save":
            doc = body["content"]
        else:
            source = version if action == "publish" else body["sourceVersion"]
            doc = snapshot(cursor, source)
        refs = validate_content(doc)
        if refs:
            cursor.execute("SELECT id, split_part(media_type,'/',1) FROM pi4.site_media WHERE id=ANY(%s)",
                           [list(refs)])
            require(dict(cursor.fetchall()) == refs)
        cursor.execute("""INSERT INTO pi4.site_revisions(version,author_id,action,source_version,content)
                          VALUES (%s,%s,%s,%s,%s::jsonb)""",
                       [version + 1, actor.id, action, source, json.dumps(doc, ensure_ascii=False)])
        return history(cursor)
