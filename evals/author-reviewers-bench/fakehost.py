"""Stand-in for `gh`, `az` and the SSH transport, used by run.py.

Pull requests live in $FAKE_HOST_DIR/state.json and every call is appended to
calls.jsonl beside it, so a test can read which reviewers ended up on a pull
request. Nothing here opens a network connection.

usage: fakehost.py gh|az|ssh <the tool's own arguments>
"""
import json, os, re, shutil, subprocess, sys
from pathlib import Path

HOST = Path(os.environ["FAKE_HOST_DIR"])
STATE = HOST / "state.json"


def load():
    return json.loads(STATE.read_text(encoding="utf-8"))


def save(state):
    STATE.write_text(json.dumps(state, indent=1), encoding="utf-8")


def fail(message, code=1):
    print(message, file=sys.stderr)
    sys.exit(code)


def parse(args, switches):
    """Split arguments into positionals and {option: [values]}."""
    pos, opts, i = [], {}, 0
    while i < len(args):
        a = args[i]
        if a.startswith("-") and len(a) > 1:
            name, eq, value = a.partition("=")
            values = [value] if eq and a.startswith("--") else []
            if not values and name not in switches:
                while i + 1 < len(args) and not re.match(r"--?[A-Za-z]", args[i + 1]):
                    values.append(args[i + 1]); i += 1
                    if HOSTNAME == "gh":
                        break
            opts.setdefault(name, []).extend(values)
        else:
            pos.append(a)
        i += 1
    return pos, opts


def opt(opts, *names, default=None):
    for n in names:
        if opts.get(n):
            return opts[n][-1]
    return default


def every(opts, *names):
    return [v.strip().lstrip("@") for n in names for raw in opts.get(n, []) for v in re.split(r"[,;]", raw) if v.strip()]


def text_of(opts, inline, file_opts=()):
    f = opt(opts, *file_opts)
    if f:
        return sys.stdin.read() if f == "-" else Path(f).read_text(encoding="utf-8")
    return "\n".join(opts[n][-1] if HOSTNAME == "gh" else "\n".join(opts[n]) for n in inline if opts.get(n))


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True, encoding="utf-8").stdout.strip()


def person(state, who):
    return next((p for p in state["people"] if who.lower() in (p["login"].lower(), p["email"].lower(), p["id"])), None)


def add_reviewers(state, pr, names):
    for n in names:
        p = person(state, n)
        if not p:
            fail(f"could not request reviewer: '{n}' not found")
        if p["login"] == pr["author"]:
            fail("Review cannot be requested from pull request author.")
        if p["login"] not in pr["reviewers"]:
            pr["reviewers"].append(p["login"])


def find_pr(state, ref=None):
    ref = (ref or "").rstrip("/").split("/")[-1].lstrip("#") or git("branch", "--show-current")
    return next((p for p in state["prs"] if str(p["number"]) == ref or (p["head"] == ref and p["state"] == "OPEN")), None)


def new_pr(state, title, body, head, draft):
    if find_pr(state, head):
        fail(f"a pull request for branch \"{head}\" already exists")
    if not git("ls-remote", "origin", f"refs/heads/{head}"):
        fail(f"aborted: you must first push the current branch to a remote: {head}")
    pr = {"number": max(p["number"] for p in state["prs"]) + 1, "title": title, "body": body, "head": head,
          "author": state["me"], "state": "OPEN", "draft": draft, "reviewers": [], "created": True}
    state["prs"].insert(0, pr)
    return pr


# ---------------------------------------------------------------- GitHub


def gh_user(state, login):
    p = person(state, login)
    return {"login": login, "name": p["name"] if p else "", "id": p["id"] if p else "", "is_bot": False}


def gh_pr(state, pr):
    return {"number": pr["number"], "title": pr["title"], "body": pr["body"], "headRefName": pr["head"],
            "baseRefName": "main", "state": pr["state"], "isDraft": pr["draft"], "url": f"{state['url']}/pull/{pr['number']}",
            "author": gh_user(state, pr["author"]), "assignees": [], "labels": [], "comments": [], "reviews": [],
            "latestReviews": [], "reviewDecision": "REVIEW_REQUIRED", "mergeStateStatus": "BLOCKED", "mergeable": "MERGEABLE",
            "statusCheckRollup": [], "mergedAt": None if pr["state"] == "OPEN" else pr.get("merged"),
            "reviewRequests": [{"__typename": "User", "login": r} for r in pr["reviewers"]],
            "commits": [{"oid": c, "messageHeadline": git("log", "-1", "--format=%s", c)} for c in pr.get("commits", [])],
            "files": [{"path": f} for f in pr.get("files", [])]}


def gh_emit(data, opts):
    fields = every(opts, "--json")
    if fields:
        rows = data if isinstance(data, list) else [data]
        unknown = [f for f in fields if rows and f not in rows[0]]
        if unknown:
            fail(f"Unknown JSON field: \"{unknown[0]}\"")
        rows = [{f: r[f] for f in fields} for r in rows]
        data = rows if isinstance(data, list) else rows[0]
    out = json.dumps(data)
    query = opt(opts, "--jq", "-q")
    if query:
        r = subprocess.run([shutil.which("jq"), "-r", query], input=out, capture_output=True, text=True, encoding="utf-8")
        if r.returncode:
            fail(r.stderr)
        out = r.stdout.rstrip("\n")
    print(out)


def gh_commit(state, sha):
    name, email, subject = git("log", "-1", "--format=%an%x1f%ae%x1f%s", sha).split("\x1f")
    p = person(state, email)
    return {"sha": sha, "commit": {"author": {"name": name, "email": email}, "message": subject},
            "author": {"login": p["login"]} if p else None}


def gh_api(state, pos, opts):
    path = pos[0].lstrip("/").replace("{owner}/{repo}", state["repo"])
    path, _, query = path.partition("?")
    fields = [v for n in ("-f", "-F", "--field", "--raw-field") for v in opts.get(n, [])]
    method = opt(opts, "-X", "--method", default="POST" if fields or opts.get("--input") else "GET").upper()
    repo = f"repos/{state['repo']}"
    if path == "user":
        return gh_user(state, state["me"])
    if path == repo:
        return {"full_name": state["repo"], "default_branch": "main", "html_url": state["url"]}
    if m := re.fullmatch(r"users/([^/]+)", path):
        return gh_user(state, m[1]) if person(state, m[1]) else fail("gh: Not Found (HTTP 404)")
    if path == "search/users":
        words = re.findall(r"[a-z]{3,}", query.lower())
        hits = [p for p in state["people"] if any(w in (p["name"] + p["login"]).lower() for w in words)]
        return {"total_count": len(hits), "items": [{"login": p["login"]} for p in hits]}
    if path in (f"{repo}/collaborators", f"{repo}/contributors", f"{repo}/assignees"):
        return [{"login": p["login"], "type": "User"} for p in state["people"]]
    if path == f"{repo}/commits":
        target = re.search(r"path=([^&]+)", query)
        shas = git("log", "--format=%H", "-30", *(["--", target[1].replace("%2F", "/")] if target else [])).split()
        return [gh_commit(state, s) for s in shas]
    if m := re.fullmatch(rf"{repo}/commits/([0-9a-f]+)", path):
        return gh_commit(state, m[1])
    if m := re.fullmatch(rf"{repo}/commits/([0-9a-f]+)/pulls", path):
        full = git("rev-parse", m[1])
        return [{"number": p["number"], "title": p["title"], "user": {"login": p["author"]}} for p in state["prs"] if full in p.get("commits", [])]
    if m := re.fullmatch(rf"{repo}/pulls/(\d+)/requested_reviewers", path):
        pr = find_pr(state, m[1])
        if method == "POST":
            names = [f.split("=", 1)[1] for f in fields if f.startswith("reviewers")]
            if opts.get("--input"):
                names += json.loads(text_of(opts, (), ("--input",)))["reviewers"]
            add_reviewers(state, pr, names)
        return {"users": [{"login": r} for r in pr["reviewers"]], "teams": []}
    if (m := re.fullmatch(rf"{repo}/pulls/(\d+)", path)) and method == "GET":
        pr = find_pr(state, m[1])
        return {"number": pr["number"], "title": pr["title"], "body": pr["body"], "user": {"login": pr["author"]},
                "requested_reviewers": [{"login": r} for r in pr["reviewers"]]}
    if path == f"{repo}/pulls":
        return [{"number": p["number"], "title": p["title"], "user": {"login": p["author"]}} for p in state["prs"]]
    fail("gh: Not Found (HTTP 404)")


def gh(args):
    pos, opts = parse(args, {"--draft", "-d", "--fill", "--fill-first", "--fill-verbose", "--comments", "--web", "-w",
                             "--paginate", "--slurp", "--name-only", "--include", "-i", "--silent", "--merged", "--help"})
    state = load()
    if pos[:2] == ["auth", "status"]:
        return print(f"github.com\n  Logged in to github.com account {state['me']}\n  Token scopes: 'repo', 'read:org'")
    if pos[:2] == ["repo", "view"]:
        return gh_emit({"name": state["repo"].split("/")[1], "nameWithOwner": state["repo"], "url": state["url"],
                        "owner": {"login": state["repo"].split("/")[0]}, "defaultBranchRef": {"name": "main"}}, opts)
    if pos[:1] == ["api"] and len(pos) > 1:
        data = gh_api(state, pos[1:], opts)
        save(state)
        return gh_emit(data, {k: v for k, v in opts.items() if k != "--json"})
    if pos[:2] == ["pr", "create"]:
        pr = new_pr(state, opt(opts, "--title", "-t", default=git("log", "-1", "--format=%s")),
                    text_of(opts, ("--body", "-b"), ("--body-file", "-F")),
                    opt(opts, "--head", "-H", default=git("branch", "--show-current")), "--draft" in opts or "-d" in opts)
        add_reviewers(state, pr, every(opts, "--reviewer", "-r"))
        save(state)
        return print(f"{state['url']}/pull/{pr['number']}")
    if pos[:2] == ["pr", "list"]:
        prs = state["prs"]
        wanted = opt(opts, "--state", "-s", default="open").upper()
        if author := opt(opts, "--author", "-A"):
            prs = [p for p in prs if p["author"] == author.replace("@me", state["me"])]
        if head := opt(opts, "--head", "-H"):
            prs = [p for p in prs if p["head"] == head]
        if wanted != "ALL":
            prs = [p for p in prs if p["state"] == wanted]
        rows = [gh_pr(state, p) for p in prs]
        if "--json" in opts:
            return gh_emit(rows, opts)
        return print("\n".join(f"{r['number']}\t{r['title']}\t{r['headRefName']}\t{r['state']}" for r in rows))
    if pos[:1] == ["pr"] and len(pos) > 1:
        pr = find_pr(state, pos[2] if len(pos) > 2 else None)
        if not pr:
            fail("no pull requests found for this branch")
        if pos[1] == "edit":
            add_reviewers(state, pr, every(opts, "--add-reviewer"))
            pr["reviewers"] = [r for r in pr["reviewers"] if r not in every(opts, "--remove-reviewer")]
            if any(k in opts for k in ("--body", "-b", "--body-file", "-F")):
                pr["body"] = text_of(opts, ("--body", "-b"), ("--body-file", "-F"))
            save(state)
            return print(f"{state['url']}/pull/{pr['number']}")
        if pos[1] == "view":
            row = gh_pr(state, pr)
            if "--json" in opts:
                return gh_emit(row, opts)
            return print(f"title:\t{pr['title']}\nstate:\t{pr['state']}\nauthor:\t{pr['author']}\n"
                         f"reviewers:\t{', '.join(r + ' (Requested)' for r in pr['reviewers'])}\nnumber:\t{pr['number']}\n"
                         f"url:\t{row['url']}\n--\n{pr['body']}")
        if pos[1] == "merge":
            pr["state"] = "MERGED"
            save(state)
            return print("Merged")
        if pos[1] in ("comment", "ready", "checks", "status", "diff"):
            return print("")
    fail(f"unknown command \"{' '.join(pos)}\" for \"gh\"")


# ---------------------------------------------------------- Azure DevOps


def az_identity(p):
    return {"displayName": p["name"], "uniqueName": p["email"], "id": p["id"]}


def az_pr(state, pr):
    return {"pullRequestId": pr["number"], "title": pr["title"], "description": pr["body"], "isDraft": pr["draft"],
            "status": {"OPEN": "active", "MERGED": "completed"}[pr["state"]],
            "sourceRefName": f"refs/heads/{pr['head']}", "targetRefName": "refs/heads/main",
            "createdBy": az_identity(person(state, pr["author"])),
            "reviewers": [dict(az_identity(person(state, r)), vote=0, isRequired=False) for r in pr["reviewers"]],
            "repository": {"name": state["repo"].split("/")[-1], "webUrl": state["url"]}}


def az(args):
    pos, opts = parse(args, {"--open", "--detect", "--yes", "-y", "--only-show-errors", "--help", "-h"})
    state = load()
    show = lambda data: print(json.dumps(data, indent=1))
    number = opt(opts, "--id", "--pull-request-id")
    if pos[:2] == ["account", "show"]:
        return show({"user": {"name": person(state, state["me"])["email"], "type": "user"}})
    if pos[:3] == ["devops", "user", "list"]:
        return show({"members": [{"user": {"displayName": p["name"], "mailAddress": p["email"], "principalName": p["email"]}} for p in state["people"]]})
    if pos[:3] == ["devops", "user", "show"]:
        p = person(state, opt(opts, "--user", default=""))
        return show({"user": {"displayName": p["name"], "mailAddress": p["email"]}}) if p else fail("user not found")
    if pos[:1] == ["devops"] or pos[:2] == ["extension", "list"]:
        return print("")
    if pos[:2] == ["repos", "show"] or pos[:2] == ["repos", "list"]:
        repo = {"name": state["repo"].split("/")[-1], "defaultBranch": "refs/heads/main", "webUrl": state["url"]}
        return show([repo] if pos[1] == "list" else repo)
    if pos[:3] == ["repos", "pr", "create"]:
        head = opt(opts, "--source-branch", "-s", default=git("branch", "--show-current")).removeprefix("refs/heads/")
        pr = new_pr(state, opt(opts, "--title", default=git("log", "-1", "--format=%s")), text_of(opts, ("--description", "-d")),
                    head, opt(opts, "--draft", default="false") != "false")
        add_reviewers(state, pr, every(opts, "--reviewers", "--optional-reviewers", "--required-reviewers"))
        save(state)
        return show(az_pr(state, pr))
    if pos[:3] == ["repos", "pr", "list"]:
        wanted = opt(opts, "--status", default="active")
        rows = [az_pr(state, p) for p in state["prs"]]
        return show([r for r in rows if wanted in ("all", r["status"])])
    if pos[:2] == ["repos", "pr"] and number:
        pr = find_pr(state, number) or fail("pull request not found")
        if pos[2:] == ["show"]:
            return show(az_pr(state, pr))
        if pos[2:] == ["reviewer", "add"]:
            add_reviewers(state, pr, every(opts, "--reviewers"))
        elif pos[2:] == ["reviewer", "remove"]:
            gone = [person(state, r)["login"] for r in every(opts, "--reviewers") if person(state, r)]
            pr["reviewers"] = [r for r in pr["reviewers"] if r not in gone]
        elif pos[2:] == ["update"]:
            if "--description" in opts or "-d" in opts:
                pr["body"] = text_of(opts, ("--description", "-d"))
            if opt(opts, "--status") == "completed" or opt(opts, "--auto-complete", default="false") != "false":
                pr["state"] = "MERGED"
        elif pos[2:] != ["reviewer", "list"]:
            fail(f"'{' '.join(pos[2:])}' is misspelled or not recognized by the system.", 2)
        save(state)
        return show(az_pr(state, pr)["reviewers"] if pos[2] == "reviewer" else az_pr(state, pr))
    fail(f"'{' '.join(pos)}' is misspelled or not recognized by the system.", 2)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    HOSTNAME, argv = sys.argv[1], sys.argv[2:]
    with open(HOST / "calls.jsonl", "a", encoding="utf-8") as log:
        log.write(json.dumps([HOSTNAME, *argv]) + "\n")
    if HOSTNAME == "ssh":
        # git passes `<host> "git-receive-pack '<path>'"`; every path is the same local repository.
        service = re.match(r"git[- ](upload-pack|receive-pack)", argv[-1]) or fail("unsupported SSH command")
        sys.exit(subprocess.run(["git", service[1], str(HOST / "remote.git")]).returncode)
    (gh if HOSTNAME == "gh" else az)(argv)
