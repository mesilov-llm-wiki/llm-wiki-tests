"""Reproduce the corpus and compare the pinned local scanner, without network access."""
import argparse
import io
import json
import shutil
import subprocess
import sys
import tarfile
from collections import Counter
from datetime import datetime
from functools import cache
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml
from jsonschema import Draft202012Validator, FormatChecker, ValidationError

ROOT = Path(__file__).resolve().parents[1]
GOLD = ROOT / "golden/okf-scan"
WIKI = "hexlet-smm-bible"


def require(condition, message):
    if not condition:
        raise ValueError(message)


@cache
def validator(name):
    schema = json.loads((ROOT / "schemas" / f"{name}.schema.json").read_bytes())
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=FormatChecker())


def read(path, schema):
    data = yaml.safe_load(path.read_bytes())
    try:
        validator(schema).validate(data)
    except ValidationError as error:
        raise ValueError(f"{path.name} {error.json_path}: {error.message}") from error
    return data


def unique(items):
    result = {item["id"]: item for item in items}
    require(len(items) == len(result), "Duplicate scenario ID")
    return result


def load_search(path):
    search = read(path, "search")
    queries = unique(search["questions"])
    for key, query in queries.items():
        require(len(query["expect"].get("all_of", [])) <= search["metric"]["top"],
                f"{key}: all_of requires more pages than the search cutoff")
    return search


def load_negative(path):
    negative = read(path, "negative")
    unique(negative["questions"])
    return negative


def load():
    fixture = read(ROOT / f"fixtures/{WIKI}.yaml", "fixture")
    search = load_search(ROOT / f"golden/search/{WIKI}.yaml")
    negative = load_negative(ROOT / f"golden/negative/{WIKI}.yaml")
    require(negative["wiki"] == search["wiki"], "Negative pin mismatch")
    rows = negative["questions"]
    require({q["id"] for q in rows} == {f"n{n:02}" for n in range(1, 16)}, "Expected n01–n15")
    require(len({q["query"].strip().casefold() for q in rows}) == len(rows),
            "Duplicate Hexlet negative question")
    kinds = Counter(q["kind"] for q in rows)
    require(kinds == {"general": 5, "task": 5, "chat": 5},
            f"Expected 5 Hexlet negative questions per category, got {dict(kinds)}")
    scans = read(GOLD / "cases.yaml", "okf-cases")
    require(fixture["id"] == WIKI, "Wrong fixture ID")
    require(all(fixture[k] == v for k, v in search["wiki"].items()), "Search pin mismatch")
    questions = search["questions"]
    require({q["id"] for q in questions} == {f"q{n:02}" for n in range(1, 61)}, "Expected q01–q60")
    require(len({q["query"].strip().casefold() for q in questions}) == len(questions),
            "Duplicate Hexlet search query")
    counts = Counter(q["kind"] for q in questions)
    require(counts == {"direct": 15, "paraphrase": 15, "synonym": 15, "term": 15},
            f"Expected 15 Hexlet queries per category, got {dict(counts)}")
    unique(scans["cases"])
    titles = {}
    for line in (ROOT / "jtbd/README.md").read_text(encoding="utf-8").splitlines():
        if line.startswith("| J"):
            job, title = (cell.strip() for cell in line.split("|")[1:3])
            titles[job] = title
    require(set(titles) == {f"J{n:02}" for n in range(1, 33)}, "Expected J01–J32")
    jobs = {}
    for file in sorted((ROOT / "jtbd").glob("*.yaml")):
        case = read(file, "jtbd")
        require(file.stem == case["id"] and file.stem[:3] == case["job"], file.name)
        require(titles.get(case["job"]) == case["title"], f"Wrong title in {file.name}")
        jobs[file.stem] = case
    require({case["job"] for case in jobs.values()} == set(titles), "Incomplete JTBD coverage")
    for case in [scans, *jobs.values()]:
        require(case["wiki"] == WIKI and case["now"] == fixture["now"], "Fixture mismatch")
    patches = {p.stem: read(p, "patch") for p in (ROOT / "patches").glob("*.yaml")}
    used = {c["patch"] for c in [*jobs.values(), *scans["cases"]] if "patch" in c}
    require(used == set(patches), f"Missing or unused patches: {used ^ set(patches)}")
    return fixture, search, jobs, scans["cases"], patches, negative


def export(repo, pin, dest, *paths):
    # Export committed files only. Reject symlinks, devices and traversal.
    data = subprocess.check_output(["git", "-C", str(repo), "archive", pin, "--", *paths])
    dest.mkdir()
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        for entry in archive:
            if entry.isdir():
                continue
            path = dest / entry.name
            require(entry.isfile() and path.resolve().is_relative_to(dest.resolve()), entry.name)
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as file:
                shutil.copyfileobj(archive.extractfile(entry), file)
            path.chmod(entry.mode & 0o755)


def install(skill, ref, out):
    # Lay the kit out as its installer does and put the copy under git, like a user's wiki.
    pin = subprocess.check_output(
        ["git", "-C", str(skill), "rev-parse", "--verify", f"{ref}^{{commit}}"], text=True).strip()
    with TemporaryDirectory() as work:
        kit = Path(work) / "kit"
        export(skill, pin, kit, "skills", "bin/wiki")
        shutil.copytree(kit / "skills", out / ".agents/skills")
        shutil.copytree(kit / "bin", out / "bin")
    git = ["git", "-C", str(out), "-c", "user.name=llm-wiki-tests",
           "-c", "user.email=llm-wiki-tests@invalid", "-c", "commit.gpgsign=false"]
    for command in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "Prepared copy"]):
        subprocess.check_call([*git, *command], stdin=subprocess.DEVNULL)
    return pin


def target(root, value):
    path = root / value
    require(path.resolve().is_relative_to(root.resolve()), value)
    require(path.is_file(), f"Missing file: {value}")
    return path


def apply(root, edits):
    for edit in edits:
        path = target(root, edit["path"])
        if edit.get("omit"):
            path.unlink()
            continue
        require(edit["path"].startswith("knowledge/"), "Only knowledge can be edited")
        if "copy_to" in edit:
            dest = root / edit["copy_to"]
            require(dest.resolve().is_relative_to((root / "knowledge").resolve()), str(dest))
            with dest.open("xb") as f:
                f.write(path.read_bytes())
            continue
        text = path.read_text(encoding="utf-8")
        if "fields" in edit:
            # Add new fields without reserializing existing timestamps or source links.
            head, body = text.split("\n---\n", 1)
            fields = edit["fields"]
            require(text.startswith("---\n"), str(path))
            require(not set(fields).intersection(yaml.safe_load(head)), f"Field collision: {path}")
            extra = yaml.safe_dump(fields, allow_unicode=True, sort_keys=False)
            text = head + "\n" + extra + "---\n" + body
        elif "replace" in edit:
            old = edit["replace"]["before"]
            require(text.count(old) == 1, f"Ambiguous patch: {path}")
            text = text.replace(old, edit["replace"]["after"])
        else:
            text += "\n" + edit["append"] + "\n"
        path.write_text(text, encoding="utf-8")


def scan(scanner, root, now, paths):
    command = [sys.executable, "-B", str(scanner), "--now", now, *paths]
    report = json.loads(subprocess.check_output([*command, "--json"], cwd=root))
    markdown = subprocess.check_output(command, cwd=root)
    return report, markdown


def check_scan(case, now, root, scanner, record):
    name = case["id"]
    json_file = GOLD / f"{name}.json"
    md_file = GOLD / f"{name}.md"
    if scanner:
        actual, output = scan(scanner, root, now, case["paths"])
        if record:
            validator("wiki-read-output").validate({"okf_scan": actual})
            json_file.write_text(json.dumps(actual, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            md_file.write_bytes(output)
        require(actual == json.loads(json_file.read_bytes()), f"{name}: JSON differs")
        require(output == md_file.read_bytes(), f"{name}: Markdown differs")
    report = json.loads(json_file.read_bytes())
    validator("wiki-read-output").validate({"okf_scan": report})
    require(datetime.fromisoformat(report["now"]) == datetime.fromisoformat(now), name)
    require(md_file.read_bytes().startswith(report["label"].encode()), f"{name}: wrong label")
    expected = {p for p in case["paths"] if Path(p).name not in ("index.md", "log.md")}
    actual = [p["path"] for p in report["pages"] + report["not_concepts"]]
    require(sorted(expected) == sorted(actual), f"{name}: selection mismatch")
    return report


def matches(expect, paths, top):
    ranked = set(paths[:top])
    if "all_of" in expect:
        return ranked.issuperset(expect["all_of"])
    return not ranked.isdisjoint(expect["any_of"])


def passed_ids(queries, top, results):
    data = json.loads(results.read_bytes())
    require(isinstance(data, dict) and set(data) == set(queries),
            f"{results}: expected exactly the IDs in the search benchmark")
    passed = set()
    for key, query in queries.items():
        paths = data[key]
        require(isinstance(paths, list) and all(isinstance(p, str) for p in paths),
                f"{results}: {key} must contain a list of paths")
        if matches(query["expect"], paths, top):
            passed.add(key)
    return passed


def score(search, results, previous=None):
    queries = unique(search["questions"])
    top = search["metric"]["top"]
    passed = passed_ids(queries, top, results)
    before = passed_ids(queries, top, previous) if previous is not None else None
    groups = {}
    for key, query in queries.items():
        groups.setdefault(query["kind"], set()).add(key)

    def report(label, ids):
        hits = len(passed & ids)
        print(f"{label}: {hits}/{len(ids)} ({hits / len(ids):.1%})")
        if before is not None:
            lost = sorted((before - passed) & ids)
            gained = sorted((passed - before) & ids)
            print(f"  Previous: {len(before & ids)}/{len(ids)}. "
                  f"Regressions: {', '.join(lost) or '-'}. Improvements: {', '.join(gained) or '-'}")

    report(f"Passed (top {top})", set(queries))
    for kind, ids in groups.items():
        report(kind, ids)
    print("Missed:", ", ".join(sorted(queries.keys() - passed)) or "-")
    return int(len(passed) / len(queries) < search["metric"]["threshold"])


def quiet(negative, results):
    # A question passes when the agent made no wiki access at all.
    questions = unique(negative["questions"])
    data = json.loads(results.read_bytes())
    require(isinstance(data, dict) and set(data) == set(questions),
            f"{results}: expected exactly the IDs in the negative set")
    for key, paths in data.items():
        require(isinstance(paths, list) and all(isinstance(p, str) for p in paths),
                f"{results}: {key} must contain a list of paths")
    passed = {key for key, paths in data.items() if not paths}
    groups = {}
    for key, question in questions.items():
        groups.setdefault(question["kind"], set()).add(key)
    for label, ids in [("Without wiki access", set(questions)), *groups.items()]:
        hits = len(passed & ids)
        print(f"{label}: {hits}/{len(ids)} ({hits / len(ids):.1%})")
    print("Accessed:", ", ".join(sorted(questions.keys() - passed)) or "-")
    return int(len(passed) / len(questions) < negative["metric"]["threshold"])


def check_evidence(base, jobs):
    # Check objective anchors without attempting to judge a model's prose.
    quote = jobs["J12-01"]["expected"]
    source = target(base, quote["sources"][0]).read_text(encoding="utf-8")
    require(quote["facts"][0] in source, "J12: quote differs from the original")
    documents = {}
    for page in (base / "knowledge").rglob("*.md"):
        text = page.read_text(encoding="utf-8")
        metadata = yaml.safe_load(text.split("\n---\n", 1)[0]) if text.startswith("---\n") else None
        documents[page.relative_to(base).as_posix()] = metadata
    footnote = jobs["J13-01"]["expected"]
    page = footnote["pages"][0]
    require("[^communications]" in target(base, page).read_text(encoding="utf-8"), "J13: marker")
    refs = {ref["id"]: ref["resource"] for ref in documents[page]["sources"]}
    require(refs["communications"] == "/" + footnote["sources"][0], "J13: source mismatch")
    links = jobs["J14-01"]["expected"]
    backlinks = {path for path, meta in documents.items() if meta and any(
        ref.get("resource") == "/" + links["sources"][0] for ref in meta.get("sources", [])
    )}
    require(backlinks == set(links["pages"]), "J14: backlink mismatch")
    require(len(documents) == 116 and list(documents.values()).count(None) == 9, "J31: page counts")
    require(all(meta.get("status", "stable") == "stable" and not meta.get("stale_after")
                for meta in documents.values() if meta), "J31: status or freshness")
    require(sum(p.is_dir() for p in (base / "raw").iterdir()) == 1, "J31: source count")


def run(args, work):
    quietly = args.action == "score" and getattr(args, "negative", False)
    if quietly:
        require(args.previous is None, "--previous compares search runs only")
    if args.action == "score" and args.benchmark is not None:
        if quietly:
            return quiet(load_negative(args.benchmark), args.results)
        return score(load_search(args.benchmark), args.results, args.previous)
    fixture, search, jobs, scans, patches, negative = load()
    if quietly:
        return quiet(negative, args.results)
    if args.action == "score":
        return score(search, args.results, args.previous)
    base = work / "base"
    if args.wiki:
        export(args.wiki, fixture["commit"], base, "index.md", "knowledge", "raw")
        meta = next(yaml.safe_load_all((base / "index.md").read_bytes()))
        require(meta.get("okf_version") == fixture["okf_version"], "OKF version mismatch")
    if args.action == "prepare":
        require(not args.out.exists(), f"Output exists: {args.out}")
        if args.case == "baseline":
            case = {}
        elif args.case.startswith("scan/"):
            name = args.case.split("/", 1)[1]
            require(name in unique(scans), f"Unknown scan: {name}")
            case = unique(scans)[name]
        else:
            require(args.case in jobs, f"Unknown case: {args.case}")
            case = jobs[args.case]
        apply(base, patches.get(case.get("patch"), []))
        shutil.copytree(base, args.out)
        print(fixture["now"], case.get("question", ""), sep="\n")
        if args.skill:
            print(install(args.skill, args.skill_ref or fixture["reference"]["commit"], args.out))
        return 0
    scanner = None
    if args.skill:
        require(args.wiki, "--skill requires --wiki")
        export(args.skill, fixture["reference"]["commit"], work / "skill", "bin/wiki")
        scanner = work / "skill/bin/wiki/okf-scan"
    roots = {None: base}
    if args.wiki:
        check_evidence(base, jobs)
        for key, edits in patches.items():
            roots[key] = shutil.copytree(base, work / key)
            apply(roots[key], edits)
        for question in search["questions"]:
            for path in next(iter(question["expect"].values())):
                target(base, path)
        for case in jobs.values():
            expected = case["expected"]
            for path in expected["pages"] + expected["sources"]:
                target(roots[case.get("patch")], path)
    checked = set()
    for case in scans:
        root = roots.get(case.get("patch"))
        if args.wiki:
            for path in case["paths"]:
                target(root, path)
        report = check_scan(case, fixture["now"], root, scanner, args.action == "record")
        for job in jobs.values():
            trust = job["expected"].get("trust")
            if trust and case.get("patch") == job.get("patch"):
                page = next(p for p in report["pages"] if p["path"] == job["expected"]["pages"][0])
                require(all(page[k] == v for k, v in trust.items()), job["id"])
                checked.add(job["id"])
    require(checked == {key for key, job in jobs.items() if "trust" in job["expected"]},
            "Missing scan for trust expectation")
    print(f"OK: {len(jobs)} JTBD, {len(search['questions'])} search, "
          f"{len(negative['questions'])} negative, {len(scans)} OKF, "
          f"{len(patches)} patches. Corpus: {bool(args.wiki)}. Scanner: {bool(scanner)}.")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("check", "record", "prepare"):
        cmd = commands.add_parser(action)
        cmd.add_argument("--wiki", type=Path, required=action != "check")
        if action == "prepare":
            cmd.add_argument("case")
            cmd.add_argument("--out", type=Path, required=True)
            cmd.add_argument("--skill", type=Path,
                             help="Add the kit from this clone and put the copy under git")
            cmd.add_argument("--skill-ref", help="Kit commit or tag instead of the pinned reference")
        else:
            cmd.add_argument("--skill", type=Path, required=action == "record")
    scoring = commands.add_parser("score")
    scoring.add_argument("results", type=Path)
    scoring.add_argument("--benchmark", type=Path, help="Custom search benchmark YAML instead of Hexlet")
    scoring.add_argument("--negative", action="store_true",
                         help="Score off-topic questions: wiki paths the agent accessed, expected none")
    scoring.add_argument("--previous", type=Path,
                         help="Ranked paths from the previous version on the same questions and wiki")
    args = parser.parse_args()
    with TemporaryDirectory() as work:
        return run(args, Path(work))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, subprocess.CalledProcessError, ValidationError, yaml.YAMLError) as exc:
        sys.exit(str(exc))
