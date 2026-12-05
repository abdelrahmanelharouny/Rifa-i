from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

from rifai.assurance import render_markdown, validate_report_document


def _write_atomic(path: Path, content: str) -> None:
    path = path.expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except OSError:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate a Rifa'i Assurance JSON report and render its Markdown view."
    )
    parser.add_argument("report", type=Path, help="Path to the generated assurance JSON report.")
    parser.add_argument("--markdown-output", type=Path, help="Write a Markdown rendering.")
    parser.add_argument(
        "--github-step-summary",
        type=Path,
        help="Append the Markdown report to a GitHub Actions step-summary file.",
    )
    args = parser.parse_args(argv)

    try:
        document = json.loads(args.report.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        print(f"Assurance report could not be read: {exc}", file=sys.stderr)
        return 1

    errors = validate_report_document(document)
    if errors:
        print("Assurance report validation failed:", file=sys.stderr)
        for error in errors:
            print(f"- {error}", file=sys.stderr)
        return 1

    markdown = render_markdown(document)
    try:
        if args.markdown_output is not None:
            _write_atomic(args.markdown_output, markdown)
        if args.github_step_summary is not None:
            summary_path = args.github_step_summary.expanduser().resolve()
            summary_path.parent.mkdir(parents=True, exist_ok=True)
            with summary_path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(markdown)
                if not markdown.endswith("\n"):
                    handle.write("\n")
    except OSError as exc:
        print(f"Assurance report output could not be written: {exc}", file=sys.stderr)
        return 1

    print(
        "Assurance report valid: "
        f"{document['summary']['status']} "
        f"({document['summary']['pass']}/{document['summary']['total']} checks passed)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
