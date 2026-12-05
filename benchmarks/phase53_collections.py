from __future__ import annotations

import argparse
import json
import platform
import statistics
import time
from pathlib import Path

from rifai import Compiler, VirtualMachine


def _program(workload: str, size: int) -> str:
    values = ", ".join(str(size - index) for index in range(size))
    prefix = f'import "@std/collections";\nlet values: int[] = [{values}];\n'
    if workload == "sort":
        body = """
let sorted: int[] = sort_int(values);
print(len(sorted));
print(sorted[0]);
print(sorted[len(sorted) - 1]);
"""
    elif workload == "set":
        body = f"""
let entries = set_new<int>(values);
let hits: int = 0;
let index: int = 1;
while (index <= {size}) {{
    if (set_contains<int>(entries, index)) {{ hits = hits + 1; }}
    index = index + 1;
}}
print(hits);
"""
    elif workload == "map":
        body = f"""
let entries = map_new<int, int>(values, values);
let hits: int = 0;
let index: int = 1;
while (index <= {size}) {{
    if (map_contains_key<int, int>(entries, index)) {{ hits = hits + 1; }}
    index = index + 1;
}}
print(hits);
"""
    elif workload == "queue":
        body = """
let entries = queue_new<int>(values);
while (queue_len<int>(entries) > 0) {
    let ignored = queue_dequeue<int>(entries);
}
print(queue_len<int>(entries));
"""
    else:
        raise ValueError(f"Unsupported workload: {workload}")
    return prefix + body


def benchmark(workloads: list[str], sizes: list[int], repeat: int) -> dict[str, object]:
    measurements: list[dict[str, object]] = []
    for workload in workloads:
        for size in sizes:
            source = _program(workload, size)
            compilation = Compiler().compile(source, source_name=f"<phase53-{workload}-{size}>")
            if not compilation.is_success or compilation.module is None:
                diagnostics = [item.message for item in compilation.diagnostics]
                raise RuntimeError(
                    f"Could not compile {workload} workload at size {size}: {diagnostics}"
                )
            samples: list[int] = []
            for _ in range(repeat):
                started = time.perf_counter_ns()
                result = VirtualMachine(max_steps=10_000_000).execute(compilation.module)
                samples.append(time.perf_counter_ns() - started)
                if not result.output:
                    raise RuntimeError(f"{workload} workload at size {size} emitted no evidence.")
            measurements.append(
                {
                    "workload": workload,
                    "size": size,
                    "repeat": repeat,
                    "samples_ns": samples,
                    "median_ns": int(statistics.median(samples)),
                }
            )
    return {
        "format": "rifai.collections.benchmark.v1",
        "python": platform.python_version(),
        "platform": platform.platform(),
        "timing_note": (
            "Informational VM execution measurements only; no machine-specific CI threshold. "
            "Compilation is excluded from the timed interval."
        ),
        "measurements": measurements,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Collect reproducible informational measurements for the Phase 51/53 generic collections."
    )
    parser.add_argument("--sizes", default="64,256,512")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--workloads", default="sort,set,map,queue")
    parser.add_argument("-o", "--output", type=Path)
    args = parser.parse_args()
    try:
        sizes = [int(value) for value in args.sizes.split(",")]
        workloads = args.workloads.split(",")
        if not sizes or any(size < 1 or size > 10_000 for size in sizes):
            raise ValueError("--sizes must contain values in the range 1..10000.")
        if args.repeat < 1 or args.repeat > 20:
            raise ValueError("--repeat must be between 1 and 20.")
        if not workloads or any(item not in {"sort", "set", "map", "queue"} for item in workloads):
            raise ValueError("--workloads supports sort,set,map,queue.")
        report = benchmark(workloads, sizes, args.repeat)
        rendered = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        if args.output is None:
            print(rendered, end="")
        else:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(rendered, encoding="utf-8", newline="\n")
            print(f"Collections benchmark report written: {args.output}")
    except (OSError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
