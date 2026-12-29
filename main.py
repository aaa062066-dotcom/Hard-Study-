"""Hard Study entry point.

The legacy module-discovery helpers remain available for rollback/audit tooling.
The running application is the redesigned four-tool personal assistant.
"""
from pathlib import Path, PurePosixPath
import sys
import zipfile


BASE_DIR = Path(__file__).resolve().parent


def _directory_sources(modules_dir):
    if not modules_dir.is_dir():
        return []
    sources = []
    for module_path in sorted(modules_dir.glob("*.py"), key=lambda item: item.name):
        if module_path.is_file():
            sources.append((
                module_path.name,
                module_path.read_text(encoding="utf-8"),
                str(module_path),
            ))
    return sources


def _archive_sources(archive_path):
    if not archive_path.is_file():
        return []
    prefixes = (
        ".fadehost/code/modules/",
        "modules/",
        "code/modules/",
    )
    with zipfile.ZipFile(archive_path, "r") as archive:
        names = archive.namelist()
        for prefix in prefixes:
            sources = []
            for member_name in names:
                member_path = PurePosixPath(member_name)
                if member_path.is_absolute() or ".." in member_path.parts:
                    continue
                if not member_name.startswith(prefix):
                    continue
                relative_name = member_name[len(prefix):]
                relative_path = PurePosixPath(relative_name)
                if (
                    not relative_name
                    or relative_path.name != relative_name
                    or relative_path.suffix != ".py"
                ):
                    continue
                info = archive.getinfo(member_name)
                if info.is_dir():
                    continue
                source = archive.read(member_name).decode("utf-8")
                sources.append((
                    relative_path.name,
                    source,
                    f"{archive_path}!/{member_name}",
                ))
            if sources:
                return sorted(sources, key=lambda item: item[0])
    return []


def discover_module_sources(base_dir=None):
    """Compatibility helper for repository audit and safe rollback checks."""
    root = Path(base_dir).resolve() if base_dir is not None else BASE_DIR
    for modules_dir in (root / "modules", root / ".fadehost" / "code" / "modules"):
        sources = _directory_sources(modules_dir)
        if sources:
            return sources
    for archive_path in (root / "modules.zip", root / ".fadehost" / "code" / "modules.zip"):
        sources = _archive_sources(archive_path)
        if sources:
            return sources
    raise FileNotFoundError(
        "لم يتم العثور على ملفات modules داخل المجلدات أو modules.zip"
    )


def main():
    base_path = str(BASE_DIR)
    if base_path not in sys.path:
        sys.path.insert(0, base_path)
    import pdf_tools
    import smart_word
    smart_word.install(pdf_tools)
    from assistant_app import main as run_assistant
    run_assistant()


if __name__ == "__main__":
    main()
