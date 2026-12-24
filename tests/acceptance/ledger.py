"""Combine one run's evidence into one row per Core scenario.

    python3 tests/acceptance/ledger.py --core core.json --browser EVIDENCE_DIR \
        --load load.json [--previous earlier-core.json] --output ledger.tsv \
        [--screen-reader result.json --manifest BUILD-MANIFEST.json]

With --reconciliation FILE it also writes the 31 FCS and 24 GF rows of
docs/CLI_FEATURE_SCENARIO_RECONCILIATION.md, each taking the worst result of the
Core rows that exercise it. That is the auditor lane; it says nothing about whether
a first-time operator finds the way without help.

A row passes only if every observation for it passed, every browser scenario named
here ran and passed, and nothing in REMAINING is still open. A missing observation
is NOT_RUN. Counts are calculated from the rows, never written by hand.
A screen-reader run on another machine counts only for the very same program files.
"""

from __future__ import annotations

import argparse
import csv
import json
from collections import Counter
from pathlib import Path

RANGES = {"U": 16, "A": 18, "E": 13, "L": 12, "S": 24, "C": 10, "P": 10, "V": 8}

# Browser scenarios (title beginnings) that must also pass on the installed build.
BROWSER = {
    "U-001": ["F31 Control login completes"],
    "U-002": ["PF05 novice requester and approver"],
    "U-004": ["G6 approver inbox"],
    "U-005": ["PF05 novice requester and approver"],
    "U-006": ["PF05 novice requester and approver"],
    "U-009": ["requester cancels and creates"],
    "U-010": ["G5 two-user request"],
    "U-011": ["PF05 changes requested"],
    "U-012": ["G4 approver schedules", "G4 delegated substitute"],
    "U-013": ["G6 requester inbox", "G12 a queue preset"],
    "U-014": ["PF05 novice administrator and member", "G9 audit search and export reject"],
    "U-015": ["G10 real browser sign-out"],
    "A-001": ["Foundation login and grouped", "Grant Foundation Administration shortcuts"],
    "A-002": ["administrator resets a password", "disabled account is enabled"],
    "A-003": ["F31 Control login completes"],
    "A-007": ["G1 browser policy selectors"],
    "A-009": ["B4 full notification template", "B4 branding remains"],
    "A-010": ["U6.06 saved revision", "B3 Administration mail-test"],
    "A-011": ["B4 delivery health"],
    "A-012": ["administrator configures accounts/profile"],
    "A-013": ["G9 admin audit search"],
    "A-014": ["G9 configuration preview", "G9 v2 imports"],
    "A-015": ["PF-04 administrator sees"],
    "A-016": ["PF05 novice administrator discovers", "administrator networks refuse",
              "SM-2 display timezone"],
    "A-018": ["first-run admin setup", "unpublished custom email template"],
    "E-002": ["P0-2B issued email link"],
    "E-003": ["PF05 actual generated approval email"],
    "E-005": ["P0-2B issued Deny link"],
    "E-009": ["an administrator replaces a lost decision mail"],
    "S-009": ["G10 real browser sign-out"],
    "S-019": ["PF05 novice administrator discovers"],
    "S-020": ["PF05 keyboard approver", "PF05 novice Grant mobile", "PF106 member mobile"],
    "S-022": ["PF05 failed account GET", "PF05 accounts must not claim"],
    "C-008": ["B5 audit explorer keeps", "PF05 FCS-011", "B4 delivery health"],
    "V-001": ["F31 Control-original login fits"],
    "V-002": ["PF106 Control AppShell links", "PF106 Control AppShell mobile"],
    "V-003": ["P0-2C task-first", "P0-2D role-scoped"],
    "V-004": ["B4 policy workspace mobile", "AUR owner visual mobile"],
    "V-005": ["PF05 novice administrator discovers"],
    "V-006": ["PF05 keyboard approver", "the review before a decision shows each value"],
    "V-007": ["PF05 failed account GET", "PF05 accounts must not claim"],
    "V-008": ["all text on every page is readable in the dark", "all text on every page is readable in the light",
              "every page works on a touch screen"],
}

# What the scenario asks for and this run could not observe.
PROVIDER = "Uses a disposable STARTTLS mail server; not observed in two mailboxes of a real provider."
REMAINING = {
    "A-010": PROVIDER, "E-001": PROVIDER, "E-011": PROVIDER, "E-013": PROVIDER,
    "S-013": "A full disk was not produced; permission, symlink and damaged-file cases were.",
    "V-006": "No screen-reader run (tests/acceptance/screen_reader.sh) of these program files was given.",
}
FCS = {
    1: "L-001 L-002", 2: "L-004 S-022", 3: "L-005", 4: "L-003 L-006", 5: "L-007 L-008",
    6: "L-009 L-010 S-014", 7: "L-011 S-016", 8: "L-001 S-001", 9: "A-003 U-015", 10: "U-002 U-003",
    11: "U-004 U-013", 12: "U-005 U-006 U-007 S-003", 13: "U-008 U-009 U-010 U-011", 14: "U-012 S-001",
    15: "A-006 A-007 A-008", 16: "A-005 E-010", 17: "A-009 A-010", 18: "E-002 E-003 E-004 E-005 E-006 E-007",
    19: "A-012 S-007", 20: "A-004", 21: "P-005 C-006 S-015", 22: "A-013 S-021", 23: "A-011 S-012",
    24: "A-014 S-023", 25: "A-015 A-016", 26: None, 27: "L-001 S-024", 28: "S-001 U-014 A-012",
    29: "L-006 S-018", 30: "P-010 S-022", 31: "A-018 A-012 U-002",
}
GF = {
    1: [1], 2: [2], 3: [3], 4: [4], 5: [5, 6, 7], 6: [9], 7: [10], 8: [11], 9: [8, 12], 10: [14, 16], 11: [13],
    12: [15], 13: [17], 14: [18], 15: [19, 20, 28], 16: [21], 17: [26], 18: [22], 19: [23], 20: [24], 21: [25],
    22: [25], 23: [9], 24: None,
}
MEASURED = {f"P-{n:03d}" for n in range(1, 11)}


def browser_results(directory: Path) -> dict[str, bool]:
    found: dict[str, bool] = {}

    def walk(suite: dict) -> None:
        for child in suite.get("suites", []):
            walk(child)
        for spec in suite.get("specs", []):
            found[spec["title"]] = found.get(spec["title"], True) and spec["ok"]

    for report in sorted(directory.glob("*.json")):
        walk(json.loads(report.read_text()))
    return found


def spoken(result: dict, manifest: dict) -> dict[str, bool]:
    """The screen-reader checks, if every program file it used is the one in this package."""
    packaged = {name: digest for name, digest in manifest["files"].items()
                if name.startswith(("web/dist/", "grant/"))}
    return result["checks"] if packaged and result["files"] == packaged else {}


def rows(core: dict, browser: dict[str, bool], load: dict, previous: dict | None, reader: dict[str, bool]):
    measured: dict[str, list[tuple[str, bool]]] = {}
    for name, passed in load.get("checks", {}).items():
        ident, _, what = name.partition(" ")
        if ident in MEASURED:
            measured.setdefault(ident, []).append((what, passed))
    for letter, last in RANGES.items():
        for number in range(1, last + 1):
            ident = f"{letter}-{number:03d}"
            observed = [("installed: " + row["observed"], row["passed"])
                        for row in core["scenarios"].get(ident, [])]
            observed += [("load: " + what, passed) for what, passed in measured.get(ident, [])]
            if ident == "V-006":
                observed += [("screen reader: " + what, passed) for what, passed in reader.items()]
            if ident == "P-008" and load.get("after_load"):
                observed.append(("load: process returned to idle; memory recorded", True))
            missing = []
            for start in BROWSER.get(ident, []):
                titles = [title for title in browser if title.startswith(start)]
                observed += [("browser: " + title, browser[title]) for title in titles]
                missing += [] if titles else ["browser scenario did not run: " + start]
            if ident in ("U-016", "C-010", "E-013"):  # A second complete run with new people and mail.
                if previous:
                    observed.append((
                        "an earlier complete run of this same package also passed",
                        previous["package_sha256"] == core["package_sha256"]
                        and not previous["failed"] and not previous["broken_parts"]))
                else:
                    missing.append("no earlier complete run was given")
            if any(not passed for _, passed in observed):
                state = "FAIL"
            elif not observed or missing:
                state = "NOT_RUN"
            elif ident in REMAINING and not any(
                    "full disk" in what or what.startswith("screen reader") for what, _ in observed):
                state = "PARTIAL"
            elif ident in MEASURED:
                state = "MEASURED_NOT_NUMERICALLY_QUALIFIED"
            else:
                state = "PASS"
            yield {
                "SCENARIO_ID": ident, "FINAL_RESULT": state,
                "OBSERVATIONS": len(observed),
                "OPEN": " ".join([*missing, REMAINING[ident] if state == "PARTIAL" else ""]).strip(),
                "EVIDENCE": " | ".join(("" if passed else "FAILED ") + what for what, passed in observed)}


def reconciliation(table: list[dict]):
    """The worst result among the rows that exercise each scenario or feature."""
    order = ["FAIL", "NOT_RUN", "EXTERNAL_GATE_PENDING", "PARTIAL", "PASS"]
    core = {row["SCENARIO_ID"]: "PASS" if row["FINAL_RESULT"].startswith("MEASURED") else row["FINAL_RESULT"]
            for row in table}

    def worst(states):
        return min(states, key=order.index)

    results = {}
    for number, names in FCS.items():
        results[number] = worst(core[name] for name in names.split()) if names else "EXTERNAL_GATE_PENDING"
        yield {"ID": f"FCS-{number:03d}", "AUDITOR_RESULT": results[number],
               "EVIDENCE": names or "Needs the real Control or Stellar Cyber product (X-001 to X-011)."}
    for number, scenarios in GF.items():
        yield {"ID": f"GF-{number:03d}",
               "AUDITOR_RESULT": worst(results[n] for n in scenarios) if scenarios else "NOT_RUN",
               "EVIDENCE": " ".join(f"FCS-{n:03d}" for n in scenarios or [])
               or "Needs independent people with their own mailboxes."}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--core", type=Path, required=True)
    parser.add_argument("--browser", type=Path, required=True)
    parser.add_argument("--load", type=Path, required=True)
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--screen-reader", type=Path)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--reconciliation", type=Path)
    args = parser.parse_args()
    core, load = json.loads(args.core.read_text()), json.loads(args.load.read_text())
    browser = browser_results(args.browser)
    previous = json.loads(args.previous.read_text()) if args.previous else None
    reader = spoken(json.loads(args.screen_reader.read_text()), json.loads(args.manifest.read_text())) \
        if args.screen_reader and args.manifest else {}
    table = list(rows(core, browser, load, previous, reader))
    reconciled = list(reconciliation(table))
    for path, lines in ((args.output, table), (args.reconciliation, reconciled)):
        if path:
            with path.open("w", newline="") as output:
                writer = csv.DictWriter(output, list(lines[0]), delimiter="\t")
                writer.writeheader()
                writer.writerows(lines)
    counts = Counter(row["FINAL_RESULT"] for row in table)
    print(json.dumps({
        "source_head": core["source_head"], "scenarios": len(table), "results": dict(counts),
        "reconciliation": dict(Counter(row["AUDITOR_RESULT"] for row in reconciled)),
        "browser": f"{sum(browser.values())}/{len(browser)}",
        "core_observations": core["observations"]}))
    raise SystemExit(bool(counts["FAIL"] or core["failed"] or core["broken_parts"]))


if __name__ == "__main__":
    main()
