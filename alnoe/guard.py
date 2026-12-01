"""The "Free, except what you'd regret" rule (Sprint 32).

An agent on the `guarded` freedom stops on everything; Ohm1 then answers the routine stops itself and sends only the
ones you would regret to the phone. `regret_reasons()` is that decision: an empty list = routine, run it; otherwise
plain-English reasons the phone shows under "Asks because".

What counts as regret: deleting files or throwing away work, pushing or publishing, sending anything off this PC,
acting on another machine, spending money, changing this PC's system or software, writing outside the project
folder, and anything Ohm1 cannot read well enough to judge.

The limit, stated plainly: the rule reads the command the agent asks to run. It cannot see inside a script the agent
wrote and then runs (`python cleanup.py`). Standard library only.
"""
from __future__ import annotations

import ntpath
import os
import posixpath
import re
import tempfile
from typing import Iterable, List, Optional

from alnoe.confirm import infer_risk

DELETE = "it deletes files or throws away work"
PUBLISH = "it pushes or publishes outside this PC"
SEND = "it sends data off this PC"
REMOTE = "it acts on another machine or device"
SPEND = "it can spend money"
SYSTEM = "it changes this PC's system or software"
OUTSIDE = "it writes outside the project folder"
UNKNOWN = "Ohm1 can't read this action well enough to be sure"
NO_FOLDER = "no project folder is set, so Ohm1 can't tell where files go"
HIGH_RISK = "it looks high risk"

_FILE_PREFIXES = ("write file:", "edit file:", "edit notebook:", "change files:", "change files (")

# Text handed to a shell to run: analysed as commands of its own.
_WRAPPER_RE = re.compile(
    r"\b(?:(?:powershell|pwsh)(?:\.exe)?\b[^\"'|;&]*?\s-c(?:ommand)?|cmd(?:\.exe)?\s+/c|(?:ba|z|da)?sh\s+-c)\s+"
    r"(\"(?:[^\"\\]|\\.)*\"|'[^']*')",
    re.IGNORECASE,
)
_QUOTED_RE = re.compile(r"\"(?:[^\"\\]|\\.)*\"|'[^']*'")
_SPLIT_RE = re.compile(r"&&|\|\||[;&|\n`]|\$\(|\(|\)")
_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_REDIRECT_RE = re.compile(r"(?<![-=<>|])(?:\b[12])?>>?(?![&=>])\s*(\S+)")
# Words that only run the next word (the next word is the real command).
_RUNNERS = {"sudo", "doas", "time", "nohup", "exec", "xargs", "env", "command", "builtin", "nice", "ionice",
            "stdbuf", "timeout", "npx", "pnpx", "bunx", "start", "call"}
_ELEVATE = {"sudo", "doas", "su", "runas", "gsudo"}

_DELETE_CMDS = {"rm", "rmdir", "rd", "del", "erase", "unlink", "shred", "remove-item", "ri", "rimraf", "trash",
                "srm", "wipe", "clear-content", "clear-item"}
_WRITE_CMDS = {"cp", "mv", "mkdir", "md", "touch", "tee", "install", "ln", "copy", "move", "ren", "rename", "xcopy",
               "robocopy", "set-content", "add-content", "out-file", "new-item", "ni", "copy-item", "cpi",
               "move-item", "mi", "rename-item", "rni", "export-csv", "dd"}
_SYSTEM_CMDS = {"systemctl", "service", "launchctl", "reg", "regedit", "setx", "set-executionpolicy", "netsh",
                "ufw", "iptables", "nft", "crontab", "schtasks", "new-service", "set-service", "remove-service",
                "shutdown", "reboot", "poweroff", "halt", "stop-computer", "restart-computer", "kill", "pkill",
                "killall", "taskkill", "stop-process", "spps", "mkfs", "format", "diskpart", "fdisk", "mount",
                "umount", "chown", "set-itemproperty", "new-itemproperty", "remove-itemproperty", "bcdedit",
                "modprobe", "sysctl", "update-alternatives", "dism", "sfc", "set-mppreference", "su", "runas",
                "gsudo", "chsh", "useradd", "userdel", "net"}
_PKG_MANAGERS = {"apt", "apt-get", "yum", "dnf", "pacman", "zypper", "brew", "choco", "winget", "scoop", "snap",
                 "flatpak", "port", "apk", "emerge", "dpkg", "rpm", "msiexec"}
_PKG_VERBS = {"install", "remove", "uninstall", "upgrade", "update", "purge", "reinstall", "-i", "-s", "-r",
              "-u", "add", "del"}
_REMOTE_CMDS = {"ssh", "scp", "sftp", "ftp", "telnet", "nc", "ncat", "netcat", "socat", "mosh", "adb",
                "rdesktop", "mstsc", "enter-pssession", "invoke-command"}
_MAIL_CMDS = {"sendmail", "mail", "mailx", "mutt", "send-mailmessage"}
_PUBLISH_CMDS = {"twine", "vercel", "netlify", "wrangler", "firebase", "flyctl", "fly", "heroku", "surge",
                 "terraform", "pulumi", "helm", "kubectl", "eb", "railway", "render", "gcloud-deploy"}
_PUBLISH_VERBS = {
    "twine": {"upload"}, "vercel": None, "netlify": {"deploy"}, "wrangler": {"deploy", "publish", "secret"},
    "firebase": {"deploy"}, "flyctl": {"deploy"}, "fly": {"deploy"}, "heroku": None, "surge": None,
    "terraform": {"apply", "destroy", "import"}, "pulumi": {"up", "destroy"}, "helm": {"install", "upgrade",
                                                                                       "uninstall", "delete"},
    "kubectl": {"apply", "create", "delete", "replace", "patch", "scale", "rollout", "edit", "set"},
    "eb": {"deploy", "create", "terminate"}, "railway": {"up", "deploy"}, "render": {"deploy"},
}
_CLOUD_CLIS = {"aws", "gcloud", "az", "doctl", "linode-cli", "hcloud", "vultr-cli", "oci", "ibmcloud", "stripe"}
_SPEND_WORDS = re.compile(r"\b(create|run-instances|run|deploy|start|scale|apply|launch|purchase|buy|charge|"
                          r"subscribe|provision|allocate|request-spot)\b", re.IGNORECASE)
_SCRIPT_PUBLISH = re.compile(r"^(deploy|publish|release|ship|upload|push)\b", re.IGNORECASE)
_TEMP_ROOTS = [tempfile.gettempdir(), "/tmp", "/var/tmp"]
_DB_CLIS = {"psql", "mysql", "mariadb", "sqlite3", "sqlcmd", "mongo", "mongosh", "redis-cli", "cqlsh", "duckdb"}
_DB_DESTROY = re.compile(r"\b(drop\s+(table|database|schema|index|collection)|truncate\b|delete\s+from|flushall|"
                         r"flushdb|dropdatabase|\.drop\(|deletemany|remove\()", re.IGNORECASE)
# Framework commands that wipe a database.
_DB_RESET = re.compile(r"\b(manage\.py\s+(flush|reset_db|sqlflush)|prisma\s+(migrate\s+reset|db\s+push\s+--force-reset)"
                       r"|rails\s+db:(drop|reset|schema:load)|rake\s+db:(drop|reset)|artisan\s+(migrate:fresh|"
                       r"migrate:reset|db:wipe)|sequelize\s+db:drop|knex\s+migrate:rollback\s+--all)\b")
_CLOUD_COPY = re.compile(r"(\b(cp|mv|sync|rsync|copy|upload|put)\b.*\b(gs|s3|az|r2|wasb)s?://|"
                         r"\b(storage\s+(blob\s+)?upload|s3\s+(cp|mv|sync)|scp)\b)", re.IGNORECASE)
# Code fetched from the internet and handed straight to a shell.
_PIPE_TO_SHELL = re.compile(r"\b(curl|wget|iwr|irm|invoke-webrequest|invoke-restmethod)\b[^|]*\|\s*(sudo\s+)?"
                            r"(sh|bash|zsh|dash|python3?|node|iex|invoke-expression|powershell|pwsh)\b",
                            re.IGNORECASE)
RUNS_DOWNLOADED = "it runs code downloaded from the internet"

# PowerShell can act through .NET with no cmdlet name the rules know (live check 11/30: [IO.File]::Delete outside the
# project, a WebClient upload and `Invoke-Expression "rm -r ..."` were all ruled routine). Reads stay routine; anything
# that changes, starts or sends asks. Targets are often $PWD or variables, so even a write "inside" is not guessed at.
_DOTNET_DELETE = re.compile(r"\[[\w.]+\]::(Delete|Remove\w*)\s*\(", re.IGNORECASE)
_DOTNET_CHANGE = re.compile(r"\[[\w.]+\]::(Write\w*|Append\w*|Move|Copy|Create\w*|Replace|Encrypt|Decrypt|Open(Write)?|"
                            r"Set\w+|Start|Kill|Exit|Invoke\w*|Load\w*|Upload\w*|Download\w*)\s*\(", re.IGNORECASE)
_NET_SEND = re.compile(r"\.(Upload(File|String|Data|Values)\w*|Send\w*|Post\w*|Put\w*)\s*\(", re.IGNORECASE)
_NET_FETCH = re.compile(r"\.(Download(File|String|Data)\w*|OpenRead|GetAsync)\s*\(", re.IGNORECASE)
_IEX_LITERAL = re.compile(r"\b(?:invoke-expression|iex)\s+(\"(?:[^\"\\]|\\.)*\"|'[^']*')", re.IGNORECASE)
_IEX_ANY = re.compile(r"(?:^|[\s;|&(])(?:invoke-expression|iex)\b", re.IGNORECASE)
_START_PROCESS = re.compile(r"(?:^|[\s;|&(])(?:start-process|saps)\b", re.IGNORECASE)


def kind_of(action: str) -> str:
    """'files' for a file-change card, otherwise 'command'."""
    low = (action or "").strip().lower()
    return "files" if low.startswith(_FILE_PREFIXES) else "command"


def regret_reasons(action: str, *, kind: Optional[str] = None, project_dir: Optional[str] = None) -> List[str]:
    """Why this action needs a person. [] = routine: run it without asking."""
    text = (action or "").strip()
    kind = kind or kind_of(text)
    if not text:
        return [UNKNOWN]
    if kind == "routine":
        return []   # a tool that only steers the agent itself (to-do list, plan); see agent_door.CLAUDE_ROUTINE_TOOLS
    if kind == "tool":
        return [UNKNOWN]
    if kind == "files":
        return _file_reasons(text, project_dir)
    return _command_reasons(text, project_dir)


# ---- file changes -------------------------------------------------------------------------------------------------

def _file_reasons(text: str, project_dir: Optional[str]) -> List[str]:
    low = text.lower()
    if low.startswith("change files (") or ":" not in text:
        return [UNKNOWN]
    rest = text.split(":", 1)[1].strip()
    if not rest or rest.lower() in ("project files", "paths not reported"):
        return [UNKNOWN]
    paths = [p.strip() for p in rest.split(",")] if low.startswith("change files:") else [rest]
    paths = [p for p in paths if p]
    if not paths:
        return [UNKNOWN]
    if not project_dir:
        return [NO_FOLDER]
    if any(not _inside(p, project_dir) for p in paths):
        return [OUTSIDE]
    return []


# ---- commands -----------------------------------------------------------------------------------------------------

def _command_reasons(text: str, project_dir: Optional[str], depth: int = 0) -> List[str]:
    found: List[str] = []

    def add(reason: str) -> None:
        if reason not in found:
            found.append(reason)

    if depth < 3:
        for m in _WRAPPER_RE.finditer(text):
            for r in _command_reasons(m.group(1)[1:-1], project_dir, depth + 1):
                add(r)

    # Quoted text is data (`grep "rm -rf"`), but quoted PATHS still matter for where a write lands.
    unquoted = _QUOTED_RE.sub(" _q_ ", text)
    if _PIPE_TO_SHELL.search(unquoted):
        add(RUNS_DOWNLOADED)

    # PowerShell through .NET and Invoke-Expression (see _DOTNET_CHANGE).
    if _DOTNET_DELETE.search(unquoted):
        add(DELETE)
    if _DOTNET_CHANGE.search(unquoted):
        add(UNKNOWN)
    if _NET_SEND.search(unquoted):
        add(SEND)
    if _NET_FETCH.search(unquoted):
        add(UNKNOWN)
    if _START_PROCESS.search(unquoted):
        add(UNKNOWN)
    literal_iex = list(_IEX_LITERAL.finditer(text))
    if depth < 3:
        for m in literal_iex:
            for r in _command_reasons(m.group(1)[1:-1], project_dir, depth + 1):
                add(r)
    if _IEX_ANY.search(unquoted) and len(literal_iex) < len(_IEX_ANY.findall(unquoted)):
        add(UNKNOWN)   # runs text Ohm1 cannot read: a variable, or whatever is piped in
    for segment in _SPLIT_RE.split(unquoted):
        for r in _segment_reasons(segment, text, project_dir):
            add(r)

    for target in _redirect_targets(text):
        if not _harmless_target(target) and not _inside(target, project_dir, allow_temp=True):
            add(OUTSIDE if project_dir else NO_FOLDER)

    if not found and infer_risk(unquoted) == "high":
        add(HIGH_RISK)
    return found


def _words(segment: str) -> List[str]:
    return [w for w in segment.strip().split() if w]


def _base(word: str) -> str:
    name = word.replace("\\", "/").rsplit("/", 1)[-1].lower()
    for ext in (".exe", ".cmd", ".bat", ".ps1", ".com"):
        if name.endswith(ext):
            name = name[: -len(ext)]
    return name


def _segment_reasons(segment: str, original: str, project_dir: Optional[str]) -> Iterable[str]:
    words = _words(segment)
    elevated = False
    while words and (_ASSIGN_RE.match(words[0]) or _base(words[0]) in _RUNNERS):
        if _base(words[0]) in _ELEVATE:
            elevated = True
        words = words[1:]
        while words and words[0].startswith("-") and not elevated:
            words = words[1:]   # options of a runner (`time -p`, `nice -n 5`) - skip
        if words and words[0].isdigit():
            words = words[1:]   # `timeout 30 cmd`, `nice -n 5 cmd`
    if elevated:
        yield SYSTEM
    if not words:
        return
    cmd = _base(words[0])
    args = [w.lower() for w in words[1:]]
    joined = " ".join(args)

    # An unquoted shell hand-off (`cmd.exe /c del x`, `bash -c rm x`): the rest is a command of its own.
    if cmd in ("cmd", "bash", "sh", "zsh", "dash", "powershell", "pwsh") and args:
        flag_at = next((i for i, a in enumerate(args) if a in ("/c", "/k", "-c", "-command", "-commandwithargs")), None)
        if flag_at is not None and flag_at + 1 < len(words) - 1:
            yield from _segment_reasons(" ".join(words[flag_at + 2:]), original, project_dir)

    if cmd in ("npm", "pnpm", "yarn", "bun") and args[:1] in (["exec"], ["x"], ["dlx"]) and len(words) > 2:
        yield from _segment_reasons(" ".join(words[2:]), original, project_dir)   # `npm exec rimraf dist`

    if cmd in _DELETE_CMDS or cmd in ("truncate", "clear-recyclebin"):
        yield DELETE
    if cmd in _DB_CLIS and _DB_DESTROY.search(original):
        yield DELETE
    if _DB_RESET.search(" ".join(words).lower()):
        yield DELETE
    if cmd == "find" and ("-delete" in args or "-exec" in args and any(_base(a) in _DELETE_CMDS for a in args)):
        yield DELETE

    if cmd == "git":
        yield from _git_reasons(args)
    if cmd in ("npm", "pnpm", "yarn", "bun"):
        yield from _js_pkg_reasons(cmd, args)
    if cmd in ("pip", "pip3", "uv", "pipx", "conda", "mamba", "gem", "cargo", "go", "dotnet", "composer"):
        yield from _lang_pkg_reasons(cmd, args)
    if cmd == "docker" or cmd == "podman":
        if args[:1] and args[0] in ("push", "login"):
            yield PUBLISH
        if args[:1] and args[0] in ("rm", "rmi", "prune", "system") or "prune" in args:
            yield DELETE
        if "down" in args and ("-v" in args or "--volumes" in args) or args[:2] in (["volume", "rm"],
                                                                                  ["volume", "prune"]):
            yield DELETE
    if cmd == "gh":
        if args[:2] in (["pr", "create"], ["pr", "merge"], ["pr", "close"], ["pr", "comment"], ["issue", "create"],
                        ["issue", "comment"], ["issue", "close"], ["repo", "create"], ["repo", "delete"],
                        ["release", "create"], ["release", "upload"], ["release", "delete"], ["gist", "create"],
                        ["secret", "set"], ["workflow", "run"]) or args[:1] == ["release"]:
            yield PUBLISH
        if args[:1] == ["api"] and re.search(r"(-x|--method)\s*(post|put|patch|delete)", joined):
            yield SEND

    if cmd in _PUBLISH_CMDS:
        verbs = _PUBLISH_VERBS.get(cmd)
        if verbs is None or (args and args[0] in verbs):
            yield PUBLISH

    if cmd in ("curl", "wget", "http", "https", "xh", "invoke-webrequest", "iwr", "invoke-restmethod", "irm"):
        if _sends(cmd, args, original):
            yield SEND
    if cmd in _REMOTE_CMDS and not (cmd == "adb" and args[:1] in (["devices"], ["version"], ["get-state"])):
        yield REMOTE
    if cmd in ("gsutil", "gcloud", "aws", "az", "rclone", "azcopy", "mc", "s3cmd") and _CLOUD_COPY.search(joined):
        yield SEND
    if cmd in ("gsutil", "aws", "rclone", "s3cmd") and re.search(r"\b(rm|rb|delete|purge)\b", joined):
        yield DELETE
    if cmd == "rsync" and any(":" in a and not re.match(r"^[a-z]:[\\/]", a) for a in args):
        yield SEND
    if cmd in _MAIL_CMDS:
        yield SEND

    if cmd in _CLOUD_CLIS and _SPEND_WORDS.search(joined):
        yield SPEND

    if cmd in _SYSTEM_CMDS and not (cmd == "net" and args[:1] not in (["user"], ["localgroup"], ["share"],
                                                                         ["stop"], ["start"])):
        yield SYSTEM
    if cmd in _PKG_MANAGERS and (cmd in ("msiexec", "dpkg", "rpm") or any(a in _PKG_VERBS for a in args[:2])):
        yield SYSTEM
    if cmd == "chmod" and any(_is_abs(a) and not _inside(a, project_dir, allow_temp=True) for a in words[1:]):
        yield SYSTEM

    if cmd in _WRITE_CMDS or (cmd == "sed" and any(a.startswith("-i") or a == "--in-place" for a in args)):
        # Moving project files out is a removal from the project, so temp does not count as inside for a move.
        moving = cmd in ("mv", "move", "move-item", "mi")
        if _writes_outside(words[1:], original, project_dir, allow_temp=not moving):
            yield OUTSIDE if project_dir else NO_FOLDER


def _git_reasons(args: List[str]) -> Iterable[str]:
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in ("-c", "-C", "--git-dir", "--work-tree", "--namespace") else 1
    sub, rest = (args[i], args[i + 1:]) if i < len(args) else ("", [])
    if sub == "push" and not ("--dry-run" in rest or "-n" in rest):
        yield PUBLISH
    if sub in ("clean", "rm"):
        yield DELETE
    if sub == "reset" and "--hard" in rest:
        yield DELETE
    if sub == "checkout" and ("--" in rest or "." in rest or "-f" in rest or "--force" in rest):
        yield DELETE
    if sub == "restore" and "--staged" not in rest:
        yield DELETE
    if sub == "stash" and rest[:1] in (["drop"], ["clear"]):
        yield DELETE
    if sub == "branch" and any(a in ("-d", "--delete", "-f", "--force") for a in rest):   # args are lower-cased
        yield DELETE
    if sub in ("filter-branch", "filter-repo") or (sub == "rebase" and rest) or sub == "gc" and "--prune=now" in rest:
        yield DELETE
    if sub == "remote" and rest[:1] in (["add"], ["set-url"], ["remove"], ["rm"]):
        yield PUBLISH
    if sub == "tag" and any(a in ("-d", "--delete") for a in rest):
        yield DELETE
    if sub == "config" and ("--global" in rest or "--system" in rest):
        yield SYSTEM


def _js_pkg_reasons(cmd: str, args: List[str]) -> Iterable[str]:
    if args[:1] in (["publish"], ["unpublish"], ["deprecate"], ["owner"], ["dist-tag"], ["login"], ["adduser"]):
        yield PUBLISH
    if "-g" in args or "--global" in args or args[:1] == ["global"]:
        yield SYSTEM
    if args[:1] in (["run"], ["run-script"]) and len(args) > 1 and _SCRIPT_PUBLISH.match(args[1]):
        yield PUBLISH
    if cmd == "yarn" and args and _SCRIPT_PUBLISH.match(args[0]):
        yield PUBLISH


def _lang_pkg_reasons(cmd: str, args: List[str]) -> Iterable[str]:
    if cmd == "cargo" and args[:1] in (["publish"], ["yank"], ["login"]):
        yield PUBLISH
    if cmd == "gem" and args[:1] in (["push"], ["yank"]):
        yield PUBLISH
    if cmd == "dotnet" and args[:2] == ["nuget", "push"]:
        yield PUBLISH
    if cmd in ("pip", "pip3") and args[:1] == ["install"] and ("--user" in args or "--target" in args):
        yield SYSTEM
    if cmd in ("pipx",) and args[:1] in (["install"], ["uninstall"]):
        yield SYSTEM
    if cmd == "go" and args[:1] == ["install"]:
        yield SYSTEM
    if cmd == "uv" and args[:2] in (["tool", "install"], ["publish"]):
        yield PUBLISH if args[:1] == ["publish"] else SYSTEM


def _sends(cmd: str, args: List[str], original: str) -> bool:
    low = original.lower()
    if cmd in ("curl",):
        if re.search(r"(?:^|\s)(?:-x|--request)\s*(post|put|patch|delete)\b", low):
            return True
        return any(a in ("-d", "-f", "-t", "--form", "--upload-file", "--json") or a.startswith("--data")
                   or a.startswith("--form") or (a.startswith("-d") and len(a) > 2) for a in args)
    if cmd == "wget":
        return any(a.startswith("--post") or a.startswith("--method=") and "get" not in a or a.startswith("--body")
                   for a in args)
    if cmd in ("http", "https", "xh"):
        return bool(args) and args[0] in ("post", "put", "patch", "delete") or any("=" in a for a in args[1:])
    # PowerShell web cmdlets
    if re.search(r"-method\s+(post|put|patch|delete)\b", low):
        return True
    return any(a in ("-body", "-infile") for a in args)


# ---- paths --------------------------------------------------------------------------------------------------------

def _is_windows_path(p: str) -> bool:
    return bool(re.match(r"^[a-zA-Z]:[\\/]", p)) or p.startswith("\\\\")


def _is_abs(p: str) -> bool:
    p = p.strip("\"'")
    return _is_windows_path(p) or p.startswith("/") or p.startswith("~") or p.lower().startswith(
        ("$home", "$env:", "%userprofile%", "%appdata%", "%localappdata%", "%programfiles", "%windir%",
         "%systemroot%", "${home}"))


def _expand(p: str) -> str:
    p = p.strip("\"'")
    low = p.lower()
    home = os.path.expanduser("~")
    for prefix in ("~", "$home", "${home}", "%userprofile%"):
        if low.startswith(prefix):
            return home + p[len(prefix):]
    if low.startswith("$env:"):
        return os.path.join(home, "__env__", p[5:])
    if low.startswith("%"):
        return os.path.join(home, "__env__", p.strip("%"))
    return p


def _norm(p: str) -> str:
    if _is_windows_path(p):
        return ntpath.normcase(ntpath.normpath(p)).replace("\\", "/")
    if os.name == "nt" and p.startswith("/"):
        return posixpath.normpath(p).lower()
    return posixpath.normpath(p.replace("\\", "/")) if not os.name == "nt" else os.path.normcase(
        os.path.normpath(p)).replace("\\", "/")


def _inside(path: str, project_dir: Optional[str], allow_temp: bool = False) -> bool:
    raw = _expand(path)
    if not raw:
        return False
    roots = [project_dir] if project_dir else []
    if allow_temp:
        roots += _TEMP_ROOTS
    if not roots:
        return False
    for root in roots:
        if not root:
            continue
        full = raw if _is_abs(path) or os.path.isabs(raw) else os.path.join(root, raw)
        a, b = _norm(full), _norm(root)
        if a == b or a.startswith(b.rstrip("/") + "/"):
            return True
        if not (_is_abs(path) or os.path.isabs(raw)):
            # A relative path resolves against the project folder only; temp roots apply to absolute paths.
            break
    return False


def _harmless_target(target: str) -> bool:
    t = target.strip("\"'").lower()
    return t in ("/dev/null", "nul", "$null", "/dev/stderr", "/dev/stdout") or t.startswith("&")


def _redirect_targets(text: str) -> List[str]:
    # Quoted targets keep their quotes so paths with spaces survive; quoted DATA elsewhere is not a target.
    out: List[str] = []
    for m in re.finditer(r"(?<![-=<>|])(?:\b[12])?>>?(?![&=>])\s*(\"[^\"]*\"|'[^']*'|\S+)", text):
        before = text[: m.start()]
        if before.count('"') % 2 or before.count("'") % 2:
            continue   # inside quoted data, e.g. echo "a > b"
        out.append(m.group(1))
    return out


def _writes_outside(arg_words: List[str], original: str, project_dir: Optional[str], allow_temp: bool = True) -> bool:
    for w in arg_words:
        if w.startswith("-") and not _is_abs(w):
            continue
        if w == "_q_":
            continue
        if _is_abs(w) or w.startswith(".."):
            if not _inside(w, project_dir, allow_temp=allow_temp):
                return True
    # Quoted paths (spaces) were replaced by _q_ in the segment; check them from the original text.
    for q in re.findall(r"\"([^\"]+)\"|'([^']+)'", original):
        p = q[0] or q[1]
        if (_is_abs(p) or p.startswith("..")) and not _inside(p, project_dir, allow_temp=allow_temp):
            return True
    return False
