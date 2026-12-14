"""An in-memory GitHub for the APK factory tests (repos, git data API, secrets, Actions runs, releases)."""
import base64
import hashlib
import itertools
import json as _json
from urllib.parse import parse_qs, urlparse


class Resp:
    def __init__(self, status=200, data=None, content=None, headers=None):
        self.status_code = status
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}
        if content is None:
            content = b"" if data is None else _json.dumps(data).encode()
        self.content = content
        self.text = content.decode("utf-8", "replace")

    def json(self):
        return _json.loads(self.content or b"null")


def _sha(*parts) -> str:
    h = hashlib.sha1()
    for p in parts:
        h.update(p if isinstance(p, bytes) else str(p).encode())
    return h.hexdigest()


class FakeGitHub:
    def __init__(self, login="octo", public_key: bytes | None = None):
        self.login = login
        self.repos: dict[str, dict] = {}
        self.blobs: dict[str, bytes] = {}
        self.trees: dict[str, dict[str, bytes]] = {}
        self.commits: dict[str, dict] = {}
        self.public_key = public_key or b"\x09" * 32
        self.calls: list[tuple[str, str]] = []
        self._ids = itertools.count(1000)
        self.logs: dict[int, str] = {}
        self.assets: dict[int, bytes] = {}
        self.fail_dispatch = 0
        self.scopes = None                # a classic token's scopes header ("repo, workflow"); None = fine-grained

    # ------------------------------------------------------------------ helpers for tests
    def files(self, full: str) -> dict[str, bytes]:
        r = self.repos[full]
        return dict(self.trees[self.commits[r["head"]]["tree"]])

    def commit_direct(self, full: str, add: dict[str, bytes]) -> str:
        """Somebody pushed files on GitHub directly (outside the bot)."""
        repo = self.repos[full]
        files = dict(self.files(full))
        files.update(add)
        t = _sha("tree", sorted(files.items()))
        self.trees[t] = files
        c = _sha("commit", t, repo["head"])
        self.commits[c] = {"tree": t}
        return c

    def runs(self, full: str) -> list[dict]:
        return self.repos[full]["runs"]

    def finish(self, full: str, success=True, apk_size=1234, failed_step="Build", log="error: cannot find symbol"):
        repo = self.repos[full]
        run = repo["runs"][-1]
        run["status"] = "completed"
        run["conclusion"] = "success" if success else "failure"
        if success:
            meta = _json.loads(self.files(full)["app.json"])
            tag = "v" + meta["version"]
            aid = next(self._ids)
            self.assets[aid] = b"APK" * (apk_size // 3)
            repo["releases"][tag] = {"tag_name": tag, "html_url": f"https://github.com/{full}/releases/tag/{tag}",
                                     "published_at": "2026-12-14T10:00:00Z",
                                     "assets": [{"id": aid, "name": meta["asset"], "size": apk_size}]}
        else:
            jid = next(self._ids)
            run["jobs"] = [{"id": jid, "conclusion": "failure", "steps": [
                {"name": "Set up job", "conclusion": "success"}, {"name": failed_step, "conclusion": "failure"}]}]
            self.logs[jid] = "\n".join(f"2026-12-14T10:00:0{i}.000Z {ln}" for i, ln in
                                       enumerate(["> Task :app:compileReleaseJavaWithJavac", log, "BUILD FAILED"]))
        return run

    # ------------------------------------------------------------------ http
    async def request(self, method, url, headers=None, json=None, params=None, timeout=None, follow_redirects=None,
                      **kw):
        u = urlparse(url)
        self.calls.append((method, u.path))
        if u.netloc == "storage.example":
            key = int(u.path.rsplit("/", 1)[1])
            if u.path.startswith("/logs/"):
                return Resp(200, content=self.logs[key].encode())
            return Resp(200, content=self.assets[key])
        if (headers or {}).get("Authorization") != "Bearer ghp_" + "a" * 36:
            return Resp(401, {"message": "Bad credentials"})
        p = u.path
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        q.update(params or {})
        return self._route(method, p, json or {}, q)

    def _route(self, m, p, body, q):
        parts = p.strip("/").split("/")
        if p == "/user" and m == "GET":
            return Resp(200, {"login": self.login, "name": "Octo Cat"},
                        headers={"X-OAuth-Scopes": self.scopes} if self.scopes is not None else None)
        if p == "/user/repos" and m == "POST":
            full = f"{self.login}/{body['name']}"
            if full in self.repos:
                return Resp(422, {"message": "Repository creation failed: name already exists on this account"})
            readme = {"README.md": b"# init\n"}
            t = _sha("tree", full, "init")
            self.trees[t] = readme
            c = _sha("commit", full, "init")
            self.commits[c] = {"tree": t}
            self.repos[full] = {"name": body["name"], "full_name": full, "private": body["private"],
                                "default_branch": "main", "head": c, "secrets": {}, "runs": [], "releases": {}}
            return Resp(201, {k: self.repos[full][k] for k in ("name", "full_name", "private", "default_branch")})
        if p == "/user/repos" and m == "GET":
            return Resp(200, [{k: r[k] for k in ("name", "full_name", "private", "default_branch")}
                              for r in self.repos.values()])
        if parts[0] != "repos" or len(parts) < 3:
            return Resp(404, {"message": "Not Found"})
        full = parts[1] + "/" + parts[2]
        rest = "/".join(parts[3:])
        repo = self.repos.get(full)
        if not repo:
            return Resp(404, {"message": "Not Found"})
        if not rest and m == "GET":
            return Resp(200, {k: repo[k] for k in ("name", "full_name", "private", "default_branch")})
        if rest == "git/ref/heads/main":
            return Resp(200, {"object": {"sha": repo["head"]}})
        if not rest and m == "PATCH":
            repo["private"] = body.get("private", repo["private"])
            return Resp(200, {k: repo[k] for k in ("name", "full_name", "private", "default_branch")})
        if rest.startswith("git/ref/tags/"):
            t = repo.setdefault("tags", {}).get(rest.split("/", 3)[3])
            return Resp(200, {"object": {"sha": t}}) if t else Resp(404, {"message": "Not Found"})
        if rest == "git/refs" and m == "POST":
            name = body["ref"].split("refs/tags/", 1)[1]
            if name in repo.setdefault("tags", {}):
                return Resp(422, {"message": "Reference already exists"})
            repo["tags"][name] = body["sha"]
            return Resp(201, {"ref": body["ref"]})
        if rest.startswith("git/refs/tags/") and m == "PATCH":
            repo.setdefault("tags", {})[rest.split("/", 3)[3]] = body["sha"]
            return Resp(200, {})
        if rest == "releases" and m == "POST":
            if body["tag_name"] in repo["releases"]:
                return Resp(422, {"message": "Validation Failed: already_exists"})
            rel = {"tag_name": body["tag_name"], "name": body["name"], "body": body["body"],
                   "html_url": f"https://github.com/{full}/releases/tag/{body['tag_name']}", "assets": []}
            repo["releases"][body["tag_name"]] = rel
            return Resp(201, rel)
        if rest.startswith("git/commits/") and m == "GET":
            return Resp(200, {"tree": {"sha": self.commits[rest.split("/")[-1]]["tree"]}})
        if rest.startswith("git/trees/") and m == "GET":
            files = self.trees[rest.split("/")[-1]]
            return Resp(200, {"tree": [{"path": k, "type": "blob", "sha": self._blob(v), "size": len(v)}
                                       for k, v in sorted(files.items())]})
        if rest.startswith("git/blobs/") and m == "GET":
            return Resp(200, {"content": base64.b64encode(self.blobs[rest.split("/")[-1]]).decode(), "encoding": "base64"})
        if rest == "git/blobs" and m == "POST":
            return Resp(201, {"sha": self._blob(base64.b64decode(body["content"]))})
        if rest == "git/trees" and m == "POST":
            files = dict(self.trees[body["base_tree"]]) if body.get("base_tree") else {}
            for e in body["tree"]:
                if "content" in e:
                    files[e["path"]] = e["content"].encode()
                elif e.get("sha") is None:
                    files.pop(e["path"], None)
                else:
                    files[e["path"]] = self.blobs[e["sha"]]
            t = _sha("tree", sorted(files.items()))
            self.trees[t] = files
            return Resp(201, {"sha": t})
        if rest == "git/commits" and m == "POST":
            c = _sha("commit", body["tree"], body["parents"], body["message"])
            self.commits[c] = {"tree": body["tree"], "message": body["message"]}
            return Resp(201, {"sha": c})
        if rest == "git/refs/heads/main" and m == "PATCH":
            repo["head"] = body["sha"]
            return Resp(200, {"object": {"sha": body["sha"]}})
        if rest == "actions/secrets/public-key":
            return Resp(200, {"key_id": "kid1", "key": base64.b64encode(self.public_key).decode()})
        if rest.startswith("actions/secrets/") and m == "PUT":
            assert body["key_id"] == "kid1"
            repo["secrets"][rest.split("/")[-1]] = body["encrypted_value"]
            return Resp(201)
        if rest == "actions/secrets":
            return Resp(200, {"secrets": [{"name": n} for n in repo["secrets"]]})
        if rest == "actions/workflows/build.yml/dispatches" and m == "POST":
            if self.fail_dispatch:
                self.fail_dispatch -= 1
                return Resp(404, {"message": "Not Found"})
            if ".github/workflows/build.yml" not in self.files(full):
                return Resp(404, {"message": "Not Found"})
            rid = next(self._ids)
            repo["runs"].append({"id": rid, "display_title": body["inputs"]["request_id"], "status": "queued",
                                 "conclusion": None, "html_url": f"https://github.com/{full}/actions/runs/{rid}",
                                 "jobs": []})
            return Resp(204)
        if rest == "actions/workflows/build.yml/runs":
            return Resp(200, {"workflow_runs": [{k: v for k, v in r.items() if k != "jobs"} for r in reversed(repo["runs"])]})
        if rest.startswith("actions/runs/"):
            rid = int(parts[5])
            run = next(r for r in repo["runs"] if r["id"] == rid)
            if rest.endswith("/cancel"):
                run.update(status="completed", conclusion="cancelled")
                return Resp(202)
            if rest.endswith("/jobs"):
                return Resp(200, {"jobs": run["jobs"]})
            return Resp(200, {k: v for k, v in run.items() if k != "jobs"})
        if rest.startswith("actions/jobs/") and rest.endswith("/logs"):
            return Resp(302, headers={"Location": f"https://storage.example/logs/{parts[5]}"})
        if rest.startswith("releases/tags/"):
            rel = repo["releases"].get(rest.split("/")[-1])
            return Resp(200, rel) if rel else Resp(404, {"message": "Not Found"})
        if rest == "releases":
            return Resp(200, list(reversed(list(repo["releases"].values()))))
        if rest.startswith("releases/assets/"):
            return Resp(302, headers={"Location": f"https://storage.example/assets/{parts[5]}"})
        return Resp(404, {"message": f"Not Found {m} {rest}"})

    def _blob(self, data: bytes) -> str:
        s = hashlib.sha1(b"blob %d\x00" % len(data) + data).hexdigest()      # the real git blob id
        self.blobs[s] = data
        return s
