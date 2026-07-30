"""Outline target: create the document once, update it thereafter.

The document id is cached in the project state file, so republishing edits the same
page instead of littering the collection with duplicates.

Authentication mirrors the sibling `outline-sync` tool: a bearer API token, plus —
for instances behind Cloudflare Access — a `CF_Authorization` cookie. Without the
cookie such an instance answers API calls with an HTML login page, which is
detected and reported as an auth problem rather than a parse error.
"""

from __future__ import annotations

import os
from typing import Any

import requests

from .. import comments as comments_mod, markers, state
from ..errors import PublishError
from .base import PublishResult, Target

DEFAULT_TIMEOUT = 30


class OutlineClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        cf_authorization: str | None = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update(
            {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        )
        if cf_authorization:
            self.session.cookies.set("CF_Authorization", cf_authorization)

    def post(self, endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
        url = f"{self.base_url}/api/{endpoint}"
        try:
            response = self.session.post(url, json=payload, timeout=self.timeout)
        except requests.RequestException as exc:
            raise PublishError(f"could not reach {url}: {exc}") from exc

        if not response.ok:
            body = (response.text or "(empty)")[:300]
            raise PublishError(f"{endpoint} failed with HTTP {response.status_code}: {body}")

        try:
            return response.json()
        except requests.exceptions.JSONDecodeError as exc:
            if (response.text or "").lstrip().startswith("<"):
                raise PublishError(
                    f"{endpoint} returned an HTML page instead of JSON, which means "
                    "authentication is required. If this Outline instance sits behind "
                    "Cloudflare Access, supply a CF_Authorization cookie via "
                    "OUTLINE_CF_AUTHORIZATION."
                ) from exc
            raise PublishError(
                f"{endpoint} returned a non-JSON body: {(response.text or '')[:200]!r}"
            ) from exc

    def info(self, document_id: str) -> dict[str, Any]:
        return self.post("documents.info", {"id": document_id})["data"]

    def create(
        self,
        title: str,
        text: str,
        collection_id: str,
        *,
        parent_document_id: str | None = None,
        publish: bool = True,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "title": title,
            "text": text,
            "collectionId": collection_id,
            "publish": publish,
        }
        if parent_document_id:
            payload["parentDocumentId"] = parent_document_id
        return self.post("documents.create", payload)["data"]

    def update(
        self, document_id: str, text: str, title: str | None = None, *, publish: bool = True
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"id": document_id, "text": text, "editMode": "replace"}
        if title is not None:
            payload["title"] = title
        if publish:
            payload["publish"] = True
        return self.post("documents.update", payload)["data"]


class OutlineTarget(Target):
    name = "outline"

    def _credentials(self) -> tuple[str, str, str | None]:
        base_url = self.option("base_url") or os.environ.get("OUTLINE_URL", "")
        if not base_url:
            raise PublishError(
                "no Outline base URL. Set targets.outline.base_url or the "
                "OUTLINE_URL environment variable."
            )

        key_env = str(self.option("api_key_env", "OUTLINE_API_TOKEN"))
        api_key = self.option("api_key") or os.environ.get(key_env, "")
        if not api_key:
            raise PublishError(
                f"no Outline API token. Set ${key_env}, or targets.outline.api_key "
                "(though an environment variable is preferable to a token in the repo)."
            )

        cf_env = str(self.option("cf_authorization_env", "OUTLINE_CF_AUTHORIZATION"))
        cf_token = self.option("cf_authorization") or os.environ.get(cf_env) or None
        return str(base_url), str(api_key), cf_token

    def _document_id(self) -> str | None:
        configured = self.option("document_id")
        if configured:
            return str(configured)
        cached = state.target_state(self.config.project.state_file, self.name)
        found = cached.get("document_id")
        return str(found) if found else None

    def publish(self, draft: str, *, dry_run: bool = False) -> PublishResult:
        steps: list[str] = []

        body = comments_mod.strip(draft)
        if body != draft:
            steps.append("stripped human comments")
        if self.option("strip_markers", True):
            body = markers.strip_markers(body)
            steps.append("stripped section markers")

        # Outline shows the title separately, so a duplicate H1 at the top of the
        # body renders twice.
        if self.option("drop_leading_heading", True):
            body = _drop_leading_heading(body)

        title = self.document_title(draft)
        document_id = self._document_id()
        should_publish = bool(self.option("publish", True))

        if dry_run:
            action = f"update document {document_id}" if document_id else "create a new document"
            steps.append(f"dry run: would {action}")
            return PublishResult(
                target=self.name,
                artifact=f"(dry run) {title}",
                detail=f"{len(body.splitlines())} lines",
                steps=steps,
            )

        base_url, api_key, cf_token = self._credentials()
        client = OutlineClient(base_url, api_key, cf_token)

        if document_id:
            data = client.update(document_id, body, title, publish=should_publish)
            steps.append(f"updated document {document_id}")
        else:
            collection_id = self.option("collection_id") or os.environ.get(
                "OUTLINE_COLLECTION_ID", ""
            )
            if not collection_id:
                raise PublishError(
                    "creating a new Outline document needs targets.outline.collection_id "
                    "(or $OUTLINE_COLLECTION_ID). To update an existing document instead, "
                    "set targets.outline.document_id."
                )
            data = client.create(
                title,
                body,
                str(collection_id),
                parent_document_id=self.option("parent_document_id"),
                publish=should_publish,
            )
            steps.append("created a new document")
            state.save_target_state(
                self.config.project.state_file,
                self.name,
                {"document_id": data.get("id")},
            )

        url = data.get("url") or ""
        artifact = f"{base_url.rstrip('/')}{url}" if url.startswith("/") else (url or title)
        return PublishResult(
            target=self.name,
            artifact=artifact,
            detail=f"updatedAt {data.get('updatedAt', 'unknown')}",
            steps=steps,
        )


def _drop_leading_heading(text: str) -> str:
    """Remove a single leading H1, which Outline would otherwise render twice."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if not line.strip():
            continue
        match = markers.HEADING_RE.match(line)
        if match and len(match.group(1)) == 1:
            remainder = lines[index + 1 :]
            while remainder and not remainder[0].strip():
                remainder.pop(0)
            return "\n".join(remainder).strip() + "\n"
        break
    return text
