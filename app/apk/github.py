"""A small GitHub REST client: just what the APK factory needs (repos, commits, secrets, Actions, releases)."""
import asyncio
import base64
import logging

import httpx

from . import sealed

log = logging.getLogger("apk.github")
API = "https://api.github.com"


class GitHubError(Exception):
    def __init__(self, status: int, message: str, he: str = ""):
        super().__init__(he or message)
        self.status = status
        self.message = message
        self.he = he or explain(status, message)


def explain(status: int, message: str) -> str:
    m = (message or "").lower()
    if status == 401:
        return "GitHub דחה את הטוקן: הוא לא תקף, נמחק או שפג תוקפו. צור טוקן חדש וחבר שוב עם /github."
    if status == 403 and "rate limit" in m:
        return "הגעת למגבלת הבקשות של GitHub לשעה. נסה שוב בעוד כמה דקות."
    if status in (403, 404) and ("not accessible" in m or "resource not accessible" in m or "permission" in m):
        return ("לטוקן חסרות הרשאות. בטוקן קלאסי סמן repo ו-workflow. בטוקן fine-grained: All repositories ו-Read and write "
                "ב-Administration, Contents, Actions, Secrets ו-Workflows.")
    if status == 422 and "name already exists" in m:
        return "כבר יש לך ריפו בשם הזה ב-GitHub."
    if status == 404:
        return "GitHub לא מצא את מה שביקשתי (ריפו או קובץ). ייתכן שהריפו נמחק או ששמו השתנה."
    if status >= 500:
        return "GitHub לא זמין כרגע. נסה שוב בעוד כמה דקות."
    return f"GitHub החזיר שגיאה {status}: {message[:150]}"


class GitHub:
    def __init__(self, token: str, client=None):
        self.token = token
        self._client = client

    @property
    def client(self):
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=60)
        return self._client

    def _headers(self, accept: str = "application/vnd.github+json") -> dict:
        return {"Authorization": f"Bearer {self.token}", "Accept": accept, "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "tg-free-hub-apk-factory"}

    async def req(self, method: str, path: str, json=None, params=None, ok=(200, 201, 202, 204), accept=None,
                  none_on_404: bool = False):
        url = path if path.startswith("http") else API + path
        try:
            r = await self.client.request(method, url, headers=self._headers(accept or "application/vnd.github+json"),
                                          json=json, params=params, timeout=60)
        except httpx.HTTPError as e:
            raise GitHubError(0, type(e).__name__, "אין חיבור ל-GitHub כרגע. נסה שוב בעוד דקה.") from None
        if r.status_code == 404 and none_on_404:
            return None
        if r.status_code not in ok:
            try:
                msg = r.json().get("message", "")
            except ValueError:
                msg = r.text[:200]
            if r.status_code == 403 and r.headers.get("x-ratelimit-remaining") == "0":
                msg = "rate limit " + msg
            raise GitHubError(r.status_code, msg)
        if r.status_code == 204 or not r.content:
            return {}
        try:
            return r.json()
        except ValueError:
            return {}

    async def _redirected(self, path: str, accept: str) -> bytes:
        """Logs and release files: GitHub answers 302 to a signed storage URL. The token is NOT sent there."""
        try:
            r = await self.client.request("GET", API + path, headers=self._headers(accept), timeout=60,
                                          follow_redirects=False)
            if r.status_code in (301, 302, 303, 307, 308):
                r = await self.client.request("GET", r.headers["location"], timeout=300, follow_redirects=True,
                                              headers={"User-Agent": "tg-free-hub-apk-factory"})
        except httpx.HTTPError as e:
            raise GitHubError(0, type(e).__name__, "ההורדה מ-GitHub נכשלה. נסה שוב.") from None
        if r.status_code != 200:
            raise GitHubError(r.status_code, r.text[:200] if hasattr(r, "text") else "")
        return r.content

    # ------------------------------------------------------------------ account and repos
    async def me(self) -> dict:
        return await self.req("GET", "/user")

    async def scopes(self) -> list[str] | None:
        """Classic token: its scopes (GitHub sends them in a header). Fine-grained token: None (no such header)."""
        try:
            r = await self.client.request("GET", API + "/user", headers=self._headers(), timeout=30)
        except httpx.HTTPError:
            return None
        raw = r.headers.get("x-oauth-scopes")
        if raw is None:
            return None
        return [x.strip() for x in raw.split(",") if x.strip()]

    async def repo(self, full: str) -> dict | None:
        return await self.req("GET", f"/repos/{full}", none_on_404=True)

    async def create_repo(self, name: str, private: bool, description: str) -> dict:
        return await self.req("POST", "/user/repos", json={
            "name": name, "private": bool(private), "description": description[:300], "auto_init": True,
            "has_issues": False, "has_wiki": False, "has_projects": False})

    async def my_repos(self, prefix: str = "") -> list[dict]:
        out, page = [], 1
        while page <= 10:
            rows = await self.req("GET", "/user/repos", params={"per_page": 100, "page": page, "affiliation": "owner",
                                                                 "sort": "updated"})
            out += [r for r in rows if r["name"].startswith(prefix)]
            if len(rows) < 100:
                break
            page += 1
        return out

    async def head(self, full: str, branch: str) -> str:
        for i in range(8):                         # a brand-new repo needs a moment before its branch exists
            ref = await self.req("GET", f"/repos/{full}/git/ref/heads/{branch}", none_on_404=True)
            if ref:
                return ref["object"]["sha"]
            await asyncio.sleep(1.5 * (i + 1))
        raise GitHubError(404, "branch not found", f"לא מצאתי את הענף {branch} בריפו {full}.")

    async def tree(self, full: str, branch: str) -> list[dict]:
        sha = await self.head(full, branch)
        commit = await self.req("GET", f"/repos/{full}/git/commits/{sha}")
        t = await self.req("GET", f"/repos/{full}/git/trees/{commit['tree']['sha']}", params={"recursive": "1"})
        return [e for e in t.get("tree", []) if e.get("type") == "blob"]

    async def blob(self, full: str, sha: str) -> bytes:
        b = await self.req("GET", f"/repos/{full}/git/blobs/{sha}")
        return base64.b64decode(b.get("content", "")) if b.get("encoding") == "base64" else b.get("content", "").encode()

    async def file(self, full: str, path: str, branch: str) -> bytes | None:
        for e in await self.tree(full, branch):
            if e["path"] == path:
                return await self.blob(full, e["sha"])
        return None

    async def commit(self, full: str, branch: str, files: dict[str, bytes], message: str,
                     delete: set[str] | None = None, executable: set[str] | None = None) -> str:
        """One commit with many files (and deletions). Returns the new commit sha."""
        head = await self.head(full, branch)
        base = (await self.req("GET", f"/repos/{full}/git/commits/{head}"))["tree"]["sha"]
        entries = []
        for path, body in files.items():
            mode = "100755" if (executable and path in executable) or path.endswith("gradlew") else "100644"
            try:
                text = body.decode("utf-8")
                if len(body) < 400_000 and "\x00" not in text:
                    entries.append({"path": path, "mode": mode, "type": "blob", "content": text})
                    continue
            except UnicodeDecodeError:
                pass
            b = await self.req("POST", f"/repos/{full}/git/blobs",
                               json={"content": base64.b64encode(body).decode(), "encoding": "base64"})
            entries.append({"path": path, "mode": mode, "type": "blob", "sha": b["sha"]})
        for path in sorted(delete or ()):
            if path not in files:
                entries.append({"path": path, "mode": "100644", "type": "blob", "sha": None})
        tree = await self.req("POST", f"/repos/{full}/git/trees", json={"base_tree": base, "tree": entries})
        c = await self.req("POST", f"/repos/{full}/git/commits",
                           json={"message": message[:500], "tree": tree["sha"], "parents": [head]})
        await self.req("PATCH", f"/repos/{full}/git/refs/heads/{branch}", json={"sha": c["sha"], "force": False})
        return c["sha"]

    async def set_private(self, full: str, private: bool) -> dict:
        return await self.req("PATCH", f"/repos/{full}", json={"private": bool(private)})

    async def set_tag(self, full: str, tag: str, sha: str) -> None:
        """A lightweight tag (v1.2.3) on a commit; moved if it already exists."""
        if await self.req("GET", f"/repos/{full}/git/ref/tags/{tag}", none_on_404=True):
            await self.req("PATCH", f"/repos/{full}/git/refs/tags/{tag}", json={"sha": sha, "force": True})
        else:
            await self.req("POST", f"/repos/{full}/git/refs", json={"ref": f"refs/tags/{tag}", "sha": sha})

    async def create_release(self, full: str, tag: str, name: str, body: str) -> dict:
        return await self.req("POST", f"/repos/{full}/releases",
                              json={"tag_name": tag, "name": name[:120], "body": body[:20000]})

    # ------------------------------------------------------------------ secrets
    async def set_secrets(self, full: str, values: dict[str, str]) -> None:
        pk = await self.req("GET", f"/repos/{full}/actions/secrets/public-key")
        for name, value in values.items():
            await self.req("PUT", f"/repos/{full}/actions/secrets/{name}",
                           json={"encrypted_value": sealed.encrypt_secret(pk["key"], value), "key_id": pk["key_id"]})

    async def secret_names(self, full: str) -> set[str]:
        r = await self.req("GET", f"/repos/{full}/actions/secrets", params={"per_page": 100}, none_on_404=True)
        return {s["name"] for s in (r or {}).get("secrets", [])}

    # ------------------------------------------------------------------ actions
    async def dispatch(self, full: str, workflow: str, branch: str, inputs: dict) -> None:
        for i in range(10):                        # a workflow file that was just pushed is not known for a few seconds
            try:
                await self.req("POST", f"/repos/{full}/actions/workflows/{workflow}/dispatches",
                               json={"ref": branch, "inputs": inputs})
                return
            except GitHubError as e:
                if e.status not in (404, 422) or i == 9:
                    raise
                await asyncio.sleep(3)

    async def find_run(self, full: str, workflow: str, request_id: str) -> dict | None:
        r = await self.req("GET", f"/repos/{full}/actions/workflows/{workflow}/runs",
                           params={"event": "workflow_dispatch", "per_page": 20}, none_on_404=True)
        for run in (r or {}).get("workflow_runs", []):
            if run.get("display_title") == request_id or run.get("name") == request_id:
                return run
        return None

    async def run(self, full: str, run_id: int) -> dict:
        return await self.req("GET", f"/repos/{full}/actions/runs/{run_id}")

    async def cancel_run(self, full: str, run_id: int) -> None:
        await self.req("POST", f"/repos/{full}/actions/runs/{run_id}/cancel", ok=(202, 204, 409))

    async def jobs(self, full: str, run_id: int) -> list[dict]:
        r = await self.req("GET", f"/repos/{full}/actions/runs/{run_id}/jobs")
        return r.get("jobs", [])

    async def job_log(self, full: str, job_id: int) -> str:
        return (await self._redirected(f"/repos/{full}/actions/jobs/{job_id}/logs", "application/vnd.github+json")
                ).decode("utf-8", "replace")

    # ------------------------------------------------------------------ releases
    async def release(self, full: str, tag: str) -> dict | None:
        return await self.req("GET", f"/repos/{full}/releases/tags/{tag}", none_on_404=True)

    async def releases(self, full: str, n: int = 15) -> list[dict]:
        return await self.req("GET", f"/repos/{full}/releases", params={"per_page": n}) or []

    async def asset(self, full: str, asset_id: int) -> bytes:
        return await self._redirected(f"/repos/{full}/releases/assets/{asset_id}", "application/octet-stream")
