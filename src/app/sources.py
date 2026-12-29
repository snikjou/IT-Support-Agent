"""The documents behind answers: links are built from retrieval results, never from model text.

A link opens the document with the signed-in user's own Storage token, so Storage decides again
whether this user may read it.
"""

import json
import posixpath
from urllib.parse import quote, unquote, urlsplit

import httpx2
from fastapi import APIRouter, HTTPException, Request
from starlette.background import BackgroundTask
from starlette.responses import StreamingResponse

from app.web_auth import STORAGE_SCOPE, Sessions

STORAGE_API = "2025-11-05"
# Shown in the browser. Anything else downloads, so a stored page can't run as this site.
INLINE_TYPES = {
    ".csv": "text/plain; charset=utf-8",
    ".json": "text/plain; charset=utf-8",
    ".md": "text/plain; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".pdf": "application/pdf",
}


def _valid_name(name: str) -> bool:
    # Dot segments would let the URL climb out of the container.
    return (
        0 < len(name) <= 1024
        and "\\" not in name
        and all(part not in ("", ".", "..") for part in name.split("/"))
    )


class Documents:
    """The documents of the two knowledge containers."""

    def __init__(self, blob_url: str, containers: list[str]):
        self.blob_url = blob_url.rstrip("/")
        self.containers = frozenset(containers)

    def locate(self, url: object) -> tuple[str, str] | None:
        """(container, blob name) of a document URL, or None for anything else."""
        if not isinstance(url, str):
            return None
        parts, base = urlsplit(url), urlsplit(self.blob_url)
        if (parts.scheme, parts.netloc.lower()) != (base.scheme, base.netloc.lower()):
            return None
        # Not split at "?" or "#": blob names may contain them unencoded.
        path = url.split(parts.netloc, 1)[1].lstrip("/")
        container, _, name = unquote(path).partition("/")
        if container not in self.containers or not _valid_name(name):
            return None
        return container, name

    def retrieved(self, output: str) -> list[tuple[str, str]]:
        """The documents in a knowledge_base_retrieve result, best first and once each."""
        try:
            documents = json.loads(output)["documents"]
            found = [self.locate(document.get("url")) for document in documents]
        except (AttributeError, KeyError, TypeError, ValueError):
            return []
        return list(dict.fromkeys(location for location in found if location))

    @staticmethod
    def link(location: tuple[str, str]) -> dict:
        container, name = location
        return {
            "name": posixpath.basename(name),
            "url": f"/sources/{quote(container)}/{quote(name)}",
        }


def sources_router(documents: Documents, http: httpx2.AsyncClient, sessions: Sessions) -> APIRouter:
    router = APIRouter()

    @router.get("/sources/{container}/{name:path}")
    async def source(container: str, name: str, request: Request):
        session = sessions.require(request)
        if container not in documents.containers or not _valid_name(name):
            raise HTTPException(404, "Document not found.")
        token = await session.tokens.get(STORAGE_SCOPE)
        if not token:
            raise HTTPException(401, "Sign in again.")
        upstream = await http.send(
            http.build_request(
                "GET",
                f"{documents.blob_url}/{quote(container)}/{quote(name)}",
                headers={"Authorization": f"Bearer {token}", "x-ms-version": STORAGE_API},
            ),
            stream=True,
        )
        if upstream.status_code != 200:
            await upstream.aclose()
            # The same answer for missing and forbidden documents.
            status = 404 if upstream.status_code in (403, 404) else 502
            raise HTTPException(status, "This document isn't available to you.")
        media_type = INLINE_TYPES.get(posixpath.splitext(name)[1].lower())
        disposition = "inline" if media_type else "attachment"
        filename = quote(posixpath.basename(name), safe="")
        # Browsers don't show a PDF that is sandboxed or may load nothing.
        pdf = media_type == "application/pdf"
        headers = {
            "Content-Disposition": f"{disposition}; filename*=UTF-8''{filename}",
            "Content-Security-Policy": "frame-ancestors 'none'"
            if pdf
            else "sandbox; default-src 'none'",
        }
        return StreamingResponse(
            upstream.aiter_bytes(),
            media_type=media_type or "application/octet-stream",
            headers=headers,
            background=BackgroundTask(upstream.aclose),
        )

    return router
