"""Deployment defaults used by the application and legacy data migrations."""

import os
import unicodedata

DEFAULT_COMPANY = os.environ.get("KB_DEFAULT_COMPANY", "示例组织")
if (
    not 1 <= len(DEFAULT_COMPANY) <= 60
    or DEFAULT_COMPANY != DEFAULT_COMPANY.strip()
    or DEFAULT_COMPANY in {".", ".."}
    or any(character in "/\\:" or unicodedata.category(character).startswith("C") for character in DEFAULT_COMPANY)
):
    raise ValueError("KB_DEFAULT_COMPANY must be a single company name")
