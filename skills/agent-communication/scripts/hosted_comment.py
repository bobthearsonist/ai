"""Preview or publish an agent-authored Markdown comment."""

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote, urlsplit


PREFIX = "\U0001f916 Agent: "
LEADING_PREFIX = re.compile(r"(?:(?:\U0001f916[ \t]+)?Agent:[ \t]*)+")
PLACEHOLDER = re.compile(r"\{\{commit:([0-9a-f]{4,64})\}\}", re.IGNORECASE)
OBJECT_ID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", re.IGNORECASE)
HEX_WORD = re.compile(r"(?<![\w#])[0-9a-f]{7,64}(?!\w)", re.IGNORECASE)
MARKDOWN_LINK = re.compile(r"\[([^\]\n]+)\]\((https://[^()\s<>]+)\)")
FENCE = re.compile(r"^[ ]{0,3}(`{3,}|~{3,})(.*)$")
LEADING_BLOCK = re.compile(r"^(?:`{3,}|~{3,}|#{1,6}\s|>\s?|[-+*]\s|\d+[.)]\s)")
SAFE_ADO_NAME = re.compile(r"[A-Za-z0-9_. -]+")


def commit_id(url):
    parts = urlsplit(url)
    path = parts.path.rstrip("/").split("/")
    if (
        parts.scheme != "https" or not parts.hostname
        or parts.username is not None or parts.password is not None
        or parts.hostname.startswith("api.")
        or parts.query or parts.fragment or re.search(r"[\s()<>\x00-\x1f]", url)
        or "_apis" in path or path[1:3] == ["api", "v3"]
        or len(path) < 4 or path[-2] not in {"commit", "commits", "+"}
        or not OBJECT_ID.fullmatch(path[-1])
    ):
        raise ValueError(f"Expected a web commit permalink with a full object ID: {url}")
    return path[-1].lower()


def format_comment(body, urls, *, bot_identity=False):
    commits = {url: commit_id(url) for url in urls}
    text = LEADING_PREFIX.sub("", body.lstrip(), count=1).strip()
    if not text:
        raise ValueError("The comment body is empty.")

    def replace(match):
        ref = match[1].lower()
        links = [url for url, sha in commits.items() if sha.startswith(ref)]
        if len(links) != 1:
            raise ValueError(f"Commit {ref} needs exactly one verified permalink; found {len(links)}.")
        return f"[{match[1]}]({links[0]})"

    def mask_commit_link(match):
        try:
            sha = commit_id(match[2])
        except ValueError:
            return match[0]
        label = match[1].strip("`")
        if re.fullmatch(r"[0-9a-fA-F]{4,64}", label):
            if not sha.startswith(label.lower()):
                raise ValueError(f"Commit label {label} does not match its permalink.")
            return " "
        return label

    lines, fence = [], None
    for line in text.splitlines(keepends=True):
        marker = FENCE.match(line)
        if fence:
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip():
                fence = None
        elif marker:
            fence = marker[1]
        else:
            line = PLACEHOLDER.sub(replace, line)
            prose = MARKDOWN_LINK.sub(mask_commit_link, line)
            if "{{commit:" in prose.lower():
                raise ValueError("Invalid commit placeholder; use {{commit:SHORT_SHA}}.")
            for match in HEX_WORD.finditer(prose):
                word = match[0]
                if OBJECT_ID.fullmatch(word) or any(sha.startswith(word.lower()) for sha in commits.values()) or (
                    any(c.isalpha() for c in word) and any(c.isdigit() for c in word)
                ):
                    raise ValueError(f"Possible unlinked commit {word}; use a verified commit link.")
        lines.append(line)
    if fence:
        raise ValueError("Close the Markdown code fence before posting.")
    prefix = "" if bot_identity else PREFIX + ("\n\n" if LEADING_BLOCK.match(text) else "")
    return prefix + "".join(lines)


def github_request(url, thread, parent, comment, body):
    if url.hostname != "github.com":
        return None
    match = re.fullmatch(r"/([\w.-]+/[\w.-]+)/(pull|issues)/([1-9][0-9]*)/?", url.path, re.ASCII)
    if not match:
        return None
    repo, kind, number = match.groups()
    if any(part in {".", ".."} for part in repo.split("/")):
        return None
    if parent or (thread and kind != "pull") or (thread and comment):
        raise ValueError("Use --thread for a GitHub inline reply; use --comment to edit an issue/PR conversation comment.")
    root = f"repos/{repo}"
    if thread:
        method, path = "POST", f"{root}/pulls/{number}/comments/{thread}/replies"
    elif comment:
        method, path = "PATCH", f"{root}/issues/comments/{comment}"
    else:
        method, path = "POST", f"{root}/issues/{number}/comments"
    return ["gh", "api", "--hostname", "github.com", "--method", method, path, "--input", "-"], {"body": body}


def ado_request(url, thread, parent, comment, body):
    parts = [unquote(part) for part in url.path.strip("/").split("/")]
    if url.hostname == "dev.azure.com" and parts:
        org = parts.pop(0)
    elif url.hostname and url.hostname.endswith(".visualstudio.com"):
        org = url.hostname.removesuffix(".visualstudio.com")
    else:
        return None
    if not re.fullmatch(r"[A-Za-z0-9-]+", org):
        return None
    args = ["az", "devops", "invoke", "--org", f"https://dev.azure.com/{org}"]
    if len(parts) == 5 and parts[1] == "_git" and parts[3] == "pullrequest":
        project, _, repo, _, number = parts
        if not all(valid_ado_name(part) for part in (project, repo)) or not positive_id(number):
            return None
        if bool(thread) != bool(comment or parent) or (parent and comment):
            raise ValueError("Use --thread and --parent to reply, or --thread and --comment to edit an Azure DevOps PR comment.")
        route = [f"project={project}", f"repositoryId={repo}", f"pullRequestId={number}"]
        resource = "pullRequestThreads"
        payload = {"content": body, "parentCommentId": parent or 0, "commentType": 1}
        if thread:
            resource = "pullRequestThreadComments"
            route.append(f"threadId={thread}")
        else:
            payload = {"comments": [payload], "status": 1}
        if comment:
            route.append(f"commentId={comment}")
            payload = {"content": body}
        area, version = "git", "7.1"
    elif len(parts) == 4 and parts[1:3] == ["_workitems", "edit"]:
        project, _, _, number = parts
        if not valid_ado_name(project) or not positive_id(number):
            return None
        if thread or parent:
            raise ValueError("Azure DevOps work item comments do not take --thread or --parent.")
        area, resource, version = "wit", "comments", "7.1-preview.4"
        route = [f"project={project}", f"workItemId={number}"]
        if comment:
            route.append(f"commentId={comment}")
        payload = {"text": body}
    else:
        return None
    return args + [
        "--area", area, "--resource", resource, "--route-parameters", *route,
        "--http-method", "PATCH" if comment else "POST", "--api-version", version,
        "--in-file", "comment.json", "--only-show-errors",
    ], payload


def valid_ado_name(value):
    return value not in {".", ".."} and bool(SAFE_ADO_NAME.fullmatch(value))


def positive_id(value):
    return bool(re.fullmatch(r"[1-9][0-9]*", value))


def run_cli(args, **kwargs):
    executable = shutil.which(args[0])
    if not executable:
        raise FileNotFoundError(f"{args[0]} must be installed to publish this draft.")
    subprocess.run([executable, *args[1:]], **kwargs)


def publish(target, thread, parent, comment, body, urls=(), *, bot_identity=False, run=run_cli):
    body = format_comment(body, urls, bot_identity=bot_identity)
    url = urlsplit(target)
    if url.scheme != "https" or url.username is not None or url.port or url.query or url.fragment:
        raise ValueError("Use the clean HTTPS PR or issue URL; pass thread and comment IDs separately.")
    request = github_request(url, thread, parent, comment, body) or ado_request(url, thread, parent, comment, body)
    if request is None:
        raise ValueError("Unsupported publish target. Keep the formatted draft (omit --publish).")
    args, payload = request
    data = json.dumps(payload, ensure_ascii=True).encode("ascii")
    if args[0] == "gh":
        run(args, input=data, check=True)
    else:
        with tempfile.TemporaryDirectory(prefix="hosted-comment-") as tmp:
            (Path(tmp) / "comment.json").write_bytes(data)
            run(args, cwd=tmp, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--body-file", required=True, type=Path, help="UTF-8 Markdown with {{commit:SHORT_SHA}} placeholders")
    parser.add_argument("--commit-url", action="append", default=[], help="verified HTTPS web permalink with a full object ID; repeat as needed")
    parser.add_argument("--bot-identity", action="store_true", help="omit the prefix only when posting under the agent's own identity")
    parser.add_argument("--publish", action="store_true", help="send instead of printing a preview; requires user authorization")
    parser.add_argument("--target", help="clean github.com PR/issue or Azure DevOps Services PR/work item URL")
    parser.add_argument("--thread", help="Azure DevOps thread ID or GitHub inline comment ID to reply to")
    parser.add_argument("--parent", help="parent comment ID for an Azure DevOps PR thread reply")
    parser.add_argument("--comment", help="existing conversation comment ID to edit")
    args = parser.parse_args()
    if any(value is not None and not positive_id(value) for value in (args.thread, args.parent, args.comment)):
        parser.error("thread, parent and comment IDs must be positive integers")
    if args.publish and not args.target:
        parser.error("--publish requires --target")
    try:
        text = args.body_file.read_text(encoding="utf-8-sig")
        if args.publish:
            publish(
                args.target, args.thread, int(args.parent) if args.parent else None, args.comment,
                text, args.commit_url, bot_identity=args.bot_identity,
            )
        else:
            body = format_comment(text, args.commit_url, bot_identity=args.bot_identity)
            sys.stdout.buffer.write((body + "\n").encode("utf-8"))
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"hosted comment: {error}\n")


if __name__ == "__main__":
    main()
