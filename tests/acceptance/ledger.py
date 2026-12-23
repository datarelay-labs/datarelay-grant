"""Combine one run's evidence into one row per Core scenario.

    python3 tests/acceptance/ledger.py --core core.json --browser EVIDENCE_DIR \
        --load load.json [--previous earlier-core.json] --output ledger.tsv

A row passes only if every observation for it passed, every browser scenario named
here ran and passed, and nothing in REMAINING is still open. A missing observation
is NOT_RUN. Counts are calculated from the rows, never written by hand.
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
    "V-006": ["PF05 keyboard approver"],
    "V-007": ["PF05 failed account GET", "PF05 accounts must not claim"],
    "V-008": ["all text on every page is readable in the dark", "all text on every page is readable in the light"],
}

# What the scenario asks for and this run could not observe.
PROVIDER = "Uses a disposable STARTTLS mail server; not observed in two mailboxes of a real provider."
REMAINING = {
    "A-010": PROVIDER, "E-001": PROVIDER, "E-011": PROVIDER, "E-013": PROVIDER,
    "S-013": "A full disk was not produced; permission, symlink and damaged-file cases were.",
    "V-006": "Keyboard only; no screen reader was used.",
    "V-008": "Themes and widths only; no measured touch-target or zoom study.",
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


def rows(core: dict, browser: dict[str, bool], load: dict, previous: dict | None):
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
            elif ident in REMAINING and not any("full disk" in what for what, _ in observed):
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


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--core", type=Path, required=True)
    parser.add_argument("--browser", type=Path, required=True)
    parser.add_argument("--load", type=Path, required=True)
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    core, load = json.loads(args.core.read_text()), json.loads(args.load.read_text())
    browser = browser_results(args.browser)
    previous = json.loads(args.previous.read_text()) if args.previous else None
    table = list(rows(core, browser, load, previous))
    with args.output.open("w", newline="") as output:
        writer = csv.DictWriter(output, list(table[0]), delimiter="\t")
        writer.writeheader()
        writer.writerows(table)
    counts = Counter(row["FINAL_RESULT"] for row in table)
    print(json.dumps({
        "source_head": core["source_head"], "scenarios": len(table), "results": dict(counts),
        "browser": f"{sum(browser.values())}/{len(browser)}",
        "core_observations": core["observations"]}))
    raise SystemExit(bool(counts["FAIL"] or core["failed"] or core["broken_parts"]))


if __name__ == "__main__":
    main()
