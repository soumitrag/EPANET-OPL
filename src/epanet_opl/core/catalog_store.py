"""Store named design pipe sets as individual JSON files in a user inventory.

Names are checked before they become file names, including Windows reserved
names. ``CatalogStore`` lists, loads, saves and deletes catalogs; saves write a
temporary file before replacing the destination. The default directory follows
APPDATA when available. Dependencies: standard-library path and regex tools
and ``core.catalog`` for the actual catalog format.
"""

import os
import re
from pathlib import Path

from epanet_opl.core.catalog import PipeCatalog, load_catalog, save_catalog

_MAX_NAME_LENGTH = 60
_FORBIDDEN = re.compile(r"[^\w .()\-]")
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
_SUFFIX = ".json"


def default_store_directory() -> Path:
    base = os.environ.get("APPDATA")
    root = Path(base) if base else Path.home() / ".config"
    return root / "EPANET-OPL" / "catalogs"


def clean_set_name(name: str) -> str:
    """Validated pipe-set name usable as a file name; raises ValueError otherwise."""
    cleaned = name.strip()
    if not cleaned:
        raise ValueError("enter a name for the pipe set")
    if len(cleaned) > _MAX_NAME_LENGTH:
        raise ValueError(f"the name must be at most {_MAX_NAME_LENGTH} characters")
    if _FORBIDDEN.search(cleaned):
        raise ValueError("use only letters, digits, spaces and . ( ) - _ in the name")
    # Windows treats device names as reserved even when followed by an extension.
    if cleaned.endswith(".") or cleaned.split(".")[0].upper() in _RESERVED:
        raise ValueError("this name is not allowed")
    return cleaned


class CatalogStore:
    def __init__(self, directory: Path | None = None) -> None:
        self.directory = directory or default_store_directory()

    def _path(self, name: str) -> Path:
        return self.directory / f"{clean_set_name(name)}{_SUFFIX}"

    def names(self) -> list[str]:
        if not self.directory.is_dir():
            return []
        return sorted((p.stem for p in self.directory.glob(f"*{_SUFFIX}")), key=str.casefold)

    def exists(self, name: str) -> bool:
        return self._path(name).is_file()

    def load(self, name: str) -> PipeCatalog:
        """Raises OSError if unreadable and ValueError if the content is invalid."""
        return load_catalog(self._path(name))

    def save(self, name: str, catalog: PipeCatalog) -> None:
        """Writes the set through a temporary file so a failure cannot corrupt an existing set."""
        path = self._path(name)
        self.directory.mkdir(parents=True, exist_ok=True)
        # Write beside the target, then replace it only after serialization succeeds.
        temporary = path.with_suffix(".tmp")
        try:
            save_catalog(catalog, temporary)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    def delete(self, name: str) -> None:
        self._path(name).unlink(missing_ok=True)
