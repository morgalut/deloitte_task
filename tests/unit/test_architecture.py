"""Dependencies point inwards: domain <- application <- infrastructure / agent / presentation."""
import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "airport_intel"
EXTERNAL = {"sqlalchemy", "psycopg", "fastapi", "langgraph", "langfuse", "langchain_core", "google", "httpx"}
OUTER = ("infrastructure", "agent", "presentation", "bootstrap")


def imports(path: Path) -> set[str]:
    found = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
    return found


def test_import_boundaries():
    problems = []
    for layer, banned in {"domain": ("application", *OUTER), "application": OUTER}.items():
        for f in (SRC / layer).rglob("*.py"):
            for name in imports(f):
                if name.split(".")[0] in EXTERNAL or any(f"airport_intel.{b}" in name for b in banned):
                    problems.append(f"{f.relative_to(SRC)} imports {name}")
    assert not problems, problems
