"""Map PR changes to disjoint Linux shards and OS parity checks."""
import json
import os
import re
import subprocess

from scripts.suites import GROUPS, validate


RULES = [
    (r"README(\.zh-CN)?\.md$", "packaging"),
    (r"skills/|src/spiceowl/(skills|agent_reference)\.py$", "guidance"),
    (r"src/spiceowl/(acp_bridge/|codex_bridge/|agent/|agent_|standalone_agent)", "agent library contracts web platform"),
    (r"src/spiceowl/(workspace_|library_bindings|local_library|circuit_vcs|rnl_design|rnl_headers)", "library agent execution contracts web"),
    (r"src/spiceowl/web/static/|tests/.*\.mjs$|scripts/build_pages", "web packaging"),
    (r"src/spiceowl/onboarding/pdk", "pdk execution remote"),
    (r"src/spiceowl/(onboarding/|hosts|remote_|server_|host_)", "remote library execution web platform"),
    (r"src/spiceowl/adctools/", "numerical waveform execution"),
    (r"docs/contracts/|src/spiceowl/(read_api|embedded)", "contracts waveform agent"),
    (r"docs/.*\.md$|LICENSE$|CONTRIBUTING.md$", ""),
]
SHARDS = ("agent", "library contracts", "execution remote", "core web packaging platform waveform numerical pdk guidance")


def route(paths, event="pull_request", mode="full", suites=""):
    full = (event == "pull_request" and not paths) or event == "schedule" or (event == "workflow_dispatch" and mode == "full" and not suites)
    selected = set()
    if event == "workflow_dispatch" and suites:
        selected = set(suites.split(","))
        if not selected <= GROUPS.keys():
            raise ValueError("Unknown suite")
    elif event == "workflow_dispatch" and mode == "quick":
        selected.update(("core", "platform", "contracts", "web"))
    elif event != "pull_request" or not paths:
        selected.update(GROUPS)
    else:
        for path in paths:
            if path.startswith("tests/test_") and path.endswith(".py"):
                owners = {k for k, v in GROUPS.items() if path[11:-3] in v}
                if not owners:
                    full = True
                selected.update(owners or GROUPS)
                continue
            for pattern, groups in RULES:
                if re.match(pattern, path):
                    selected.update(groups.split())
                    break
            else:
                selected.update(GROUPS)
                full = True
    if selected.intersection({"library", "agent", "contracts"}):
        selected.add("guidance")
    if selected and event == "pull_request":
        selected.add("core")
    jobs = []
    def add(system, groups, version="3.12"):
        if groups:
            jobs.append(dict(os=system + "-latest", suite=",".join(sorted(groups)), python=version))
    for shard in SHARDS:
        add("ubuntu", selected.intersection(shard.split()))
    if full:
        for version in ("3.11", "3.13"):
            add("ubuntu", selected, version)
    parity = selected if full else selected.intersection({"platform", "remote", "library", "packaging"})
    if "agent" in selected and not full:
        parity = parity | {"agent"}
    if event == "pull_request" and not full and all(p.startswith(("skills/", "docs/")) or
            p in ("README.md", "README.zh-CN.md", "src/spiceowl/skills.py", "src/spiceowl/agent_reference.py")
            for p in paths) and paths:
        parity = set()
    for system in ("windows", "macos"):
        add(system, parity)
    return dict(matrix={"include": jobs}, run=bool(jobs), web="web" in selected,
                extras=bool(selected & {"contracts", "waveform", "numerical", "packaging"}),
                systems=["ubuntu-latest", "windows-latest", "macos-latest"] if full else ["ubuntu-latest"],
                setup="packaging" in selected, docs=not selected or any(p.endswith(".md") for p in paths))


if __name__ == "__main__":
    validate()
    event = os.environ["GITHUB_EVENT_NAME"]
    paths = []
    if event == "pull_request":
        diff = subprocess.run(["git", "diff", "--no-renames", "--name-only", "-z",
                               os.environ["BASE"] + "..." + os.environ["HEAD_SHA"]], capture_output=True)
        if not diff.returncode:
            paths = diff.stdout.decode().strip("\0").split("\0") if diff.stdout else []
    plan = route(paths, event, os.getenv("MODE", "full"), os.getenv("SUITES", ""))
    print(plan)
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        for key, value in plan.items():
            print(key + "=" + json.dumps(value), file=out)
