"""Load forms.json / caste.json and validate site adapters against them.

forms.json is the single source of truth for field ids, types, questions and
document rules (STRUCT-1). A site adapter maps those field ids to selectors on
one website; an adapter that misses a field used by its forms fails to load.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
ADAPTER_DIR = ROOT / "extension" / "adapters"


class AdapterError(ValueError):
    """Raised when a site adapter doesn't match forms.json."""


@dataclass(frozen=True)
class Catalog:
    fields: dict
    forms: dict
    option_lists: dict
    services: dict = field(default_factory=dict)

    def form(self, form_id: str) -> dict:
        if form_id not in self.forms:
            raise KeyError(f"unknown form: {form_id}")
        return self.forms[form_id]

    def field(self, field_id: str) -> dict:
        return self.fields[field_id]

    def options_for(self, field_id: str) -> list[dict]:
        key = self.fields[field_id].get("options")
        return self.option_lists.get(key, []) if key else []

    def spoken_fields(self, form_id: str) -> list[str]:
        return [f for f in self.form(form_id)["fields"] if self.fields[f].get("spoken")]

    def extended(self, fields: dict, forms: dict, option_lists: dict) -> "Catalog":
        """A copy with a page-mode form added (its field defs win over the shared ones)."""
        return Catalog(fields={**self.fields, **fields}, forms={**self.forms, **forms},
                       option_lists={**self.option_lists, **option_lists}, services=self.services)


def load_catalog(data_dir: Path = DATA_DIR) -> Catalog:
    forms = json.loads((data_dir / "forms.json").read_text(encoding="utf-8"))
    caste = json.loads((data_dir / "caste.json").read_text(encoding="utf-8"))
    option_lists = dict(forms["option_lists"])
    option_lists["caste"] = caste["options"]
    for form_id, form in forms["forms"].items():
        for fid in form["fields"] + form["required"]:
            if fid not in forms["fields"]:
                raise ValueError(f"form {form_id} uses unknown field {fid}")
    services = {k: v for k, v in forms.get("services", {}).items() if not k.startswith("_")}
    for form_id, form in forms["forms"].items():  # the hand-mapped forms double as services
        if form.get("match"):
            services.setdefault(form_id, {"title": form["title"], "match": form["match"], "documents": form["documents"]})
    return Catalog(fields=forms["fields"], forms=forms["forms"], option_lists=option_lists, services=services)


def validate_adapter(adapter: dict, catalog: Catalog) -> None:
    """Fail loudly if an adapter misses any field of a form it claims to serve."""
    for key in ("id", "url_patterns", "fingerprint", "forms"):
        if key not in adapter:
            raise AdapterError(f"adapter missing '{key}'")
    for form_id, page in adapter["forms"].items():
        form = catalog.form(form_id)
        mapped = page.get("fields", {})
        missing = [f for f in form["fields"] if f not in mapped]
        if missing:
            raise AdapterError(f"adapter {adapter['id']} form {form_id} has no selector for: {', '.join(missing)}")
        unknown = [f for f in mapped if f not in catalog.fields]
        if unknown:
            raise AdapterError(f"adapter {adapter['id']} maps unknown fields: {', '.join(unknown)}")
        if "submit" not in page:
            raise AdapterError(f"adapter {adapter['id']} form {form_id} has no submit selector")


def load_adapters(catalog: Catalog, adapter_dir: Path = ADAPTER_DIR) -> dict[str, dict]:
    adapters = {}
    for path in sorted(adapter_dir.glob("*.json")):
        adapter = json.loads(path.read_text(encoding="utf-8"))
        validate_adapter(adapter, catalog)
        adapters[adapter["id"]] = adapter
    return adapters
