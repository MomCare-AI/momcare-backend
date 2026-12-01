"""Small helper for editing the two Postman collections in docs/api/.

Used by each roadmap phase so that every new endpoint lands in Postman in the
same change (roadmap rule 5). Not imported by the application.

    from scripts.postman import Collection
    web = Collection.web()
    web.upsert("Data Bounds", "List Effective Data Bounds", "GET",
               "/api/data-bounds/?patient={{patient_id}}", description="...")
    web.save()

`upsert` replaces a request with the same name in the same folder, so
re-running a phase's script is idempotent.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

API_DIR = Path(__file__).resolve().parent.parent / "docs" / "api"
WEB = API_DIR / "MomCare Platform.postman_collection.json"
MOBILE = API_DIR / "MomCare Mobile.postman_collection.json"


def _url(path: str) -> dict[str, Any]:
    raw = "{{base_url}}" + path
    path_part, _, query = path.partition("?")
    url: dict[str, Any] = {
        "raw": raw,
        "host": ["{{base_url}}"],
        "path": [p for p in path_part.strip("/").split("/")] + ([""] if path_part.endswith("/") else []),
    }
    if query:
        url["query"] = [
            {"key": k, "value": v} for k, _, v in (pair.partition("=") for pair in query.split("&") if pair)
        ]
    return url


class Collection:
    def __init__(self, path: Path):
        self.path = path
        self.data = json.loads(path.read_text(encoding="utf-8"))

    @classmethod
    def web(cls) -> Collection:
        return cls(WEB)

    @classmethod
    def mobile(cls) -> Collection:
        return cls(MOBILE)

    def folder(self, name: str, description: str | None = None) -> dict[str, Any]:
        for item in self.data["item"]:
            if item.get("name") == name and "item" in item:
                if description is not None:
                    item["description"] = description
                return item
        folder: dict[str, Any] = {"name": name, "item": []}
        if description is not None:
            folder["description"] = description
        self.data["item"].append(folder)
        return folder

    def upsert(
        self,
        folder: str,
        name: str,
        method: str,
        path: str,
        *,
        description: str,
        body: Any = None,
        headers: dict[str, str] | None = None,
        auth: bool = True,
        test_script: list[str] | None = None,
        form: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        request: dict[str, Any] = {
            "method": method,
            "header": [{"key": k, "value": v} for k, v in (headers or {}).items()],
            "url": _url(path),
            "description": description,
        }
        if body is not None:
            request["header"].append({"key": "Content-Type", "value": "application/json"})
            request["body"] = {
                "mode": "raw",
                "raw": json.dumps(body, indent=2, ensure_ascii=False),
                "options": {"raw": {"language": "json"}},
            }
        if form is not None:
            request["body"] = {"mode": "formdata", "formdata": form}
        if not auth:
            request["auth"] = {"type": "noauth"}
        item: dict[str, Any] = {"name": name, "request": request, "response": []}
        if test_script:
            item["event"] = [{"listen": "test", "script": {"type": "text/javascript", "exec": test_script}}]
        target = self.folder(folder)
        for i, existing in enumerate(target["item"]):
            if existing.get("name") == name:
                target["item"][i] = item
                return item
        target["item"].append(item)
        return item

    def find(self, folder: str, name: str) -> dict[str, Any]:
        for item in self.folder(folder)["item"]:
            if item.get("name") == name:
                return item
        raise KeyError(f"{folder} / {name}")

    def rename_folder(self, old: str, new: str) -> None:
        for item in self.data["item"]:
            if item.get("name") == old:
                item["name"] = new

    def save(self) -> None:
        self.path.write_text(json.dumps(self.data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
