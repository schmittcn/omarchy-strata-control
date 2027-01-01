#!/usr/bin/env python3
"""Run Strata models through `strata` profiles, with your own settings kept in a patch file.

Setup and updates rewrite the run configs in the Strata folder, so settings put
there by hand get lost. This tool keeps them in ~/.config/strata/patches.json
and writes a patched copy of each config to ~/.config/strata/configs/
(<id>-<hash>.json); the profile omarchy-<id> points at that copy and is what `strata runtime` starts.
A profile of that name that points anywhere else is the person's own: it is left alone.

  strata-profiles.py info          JSON snapshot for the bar plugin
  strata-profiles.py details       JSON: strata version, size and memory split per model
  strata-profiles.py status        JSON telemetry snapshot of the running server (`strata status`) plus "cpu"
  strata-profiles.py apply [ID..]  rebuild patched configs and profiles (all by default)
  strata-profiles.py start ID      stop what runs, apply ID, start it and wait until ready
  strata-profiles.py stop          stop every running profile
  strata-profiles.py edit          create the patch file if missing and print its path
  strata-profiles.py clean         stop and remove this tool's profiles and logs; patched configs and patches.json stay

  strata-profiles.py idle-stop MIN stop the served model when it has had no request for MIN minutes
  strata-profiles.py autostart-due "yes" once per login, when no model runs (the bar plugin's "Start last used model at login")
  strata-profiles.py crashed ID    why ID's server ended on its own since the last start, told once (for the bar's notification)
  strata-profiles.py update-check  is there a newer Strata? ($STRATA_UPDATE_CHECK, else `strata update --check`)
  strata-profiles.py context ID N  give ID a context of N tokens in the patch file and apply it; "default" takes that out again
  strata-profiles.py connect [APP] set up an app (opencode, claude-code, ...) for the running model; asks which, and before writing
  strata-profiles.py add-model     Strata's own setup for another model, without starting it
  strata-profiles.py monitor       `strata monitor`, the terminal UI, with the resolved command

STRATA_CLI picks the strata command (default `strata`). For a source checkout, its folder is enough:
  STRATA_CLI=/path/to/Strata
A full command written for a checkout from before Strata 0.2.16 (/path/to/Strata/bin/strata, .venv) keeps
working: paths the 0.2.16 layout moved into terminal/ are followed there.

patches.json maps comma-separated globs on the model id to a patch; matching
patches apply in file order, so put "*" first and specific ids after it:

  {
    "*":       {"profile": {"port": 8095}, "env": {"STRATA_HIP_PROMPT_F16": "1"}},
    "coder-*": {"args": {"--max-context": "131072"},
                "set": {"sampling": {"temperature": 0.6}}}
  }

  args     "--flag": "value" sets or appends it, true adds a bare flag, null removes it
  env      merged into the config's env; null removes a variable
  set      replaces top-level config keys; null removes the key
  profile  serving overrides for `strata profile set` (port, parallel, host, ...)
  base     makes the entry a model of its own: its key is the new id, on the config of the installed model named here
"""
import fnmatch
import hashlib
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

CONF = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "strata"
PATCHES = CONF / "patches.json"
CONFIGS = CONF / "configs"
# Strata's own folders, found as Strata finds them (strata_control/profiles.py profile_dir, runtime.py runtime_dir).
# Which profiles exist and what they point at is always asked of Strata (`strata profile list`), which reads the folder
# it really uses; these paths only find the files clean() removes, and let polling skip a profile with no live instance.
PROFILES = Path(os.environ.get("STRATA_PROFILE_DIR") or CONF / "profiles").expanduser()
RUNTIME = Path(os.environ.get("STRATA_RUNTIME_DIR")
               or Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "strata" / "runtime").expanduser()
# the instances this tool started, {profile: instance id}: the only servers it reports, stops or signals
LAUNCH_ENV = "STRATA_CONTROL_LAUNCH"
LAUNCH_LIMIT = 3600   # seconds a start is followed: Strata's engine check before the host (minutes) + its 600 s wait
STARTED = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "strata-control" / "started.json"
os.environ["PATH"] = f"{Path.home()}/.local/bin:{os.environ.get('PATH', '')}"


def moved(tok):
    """A path token (or NAME=path) that does not exist, but does under a terminal/ folder above it: Strata 0.2.16 moved
    a checkout's bin/, .venv and serve/ into terminal/.  Anything else comes back unchanged."""
    name, eq, val = tok.partition("=") if re.match(r"[A-Za-z_][A-Za-z0-9_]*=", tok) else ("", "", tok)
    p = Path(val)
    if p.is_absolute() and not p.exists():
        for parent in p.parents:
            alt = parent / "terminal" / p.relative_to(parent)
            if alt.exists():
                return name + eq + str(alt)
    return tok


def resolve_cli(cmd):
    """The strata command as an argv: a checkout folder becomes its bin/strata with its .venv's Python (terminal/
    first, the 0.2.16 layout, then the folder itself), and an older command's moved paths are followed."""
    parts = shlex.split(cmd or "strata")
    if len(parts) == 1 and Path(parts[0]).expanduser().is_dir():
        root = Path(parts[0]).expanduser()
        for base in (root / "terminal", root):
            if (base / "bin" / "strata").is_file():
                py = base / ".venv" / "bin" / "python"
                return (["env", f"STRATA_PYTHON={py}"] if py.is_file() else []) + [str(base / "bin" / "strata")]
    return [moved(t) for t in parts]


# the strata CLI to use; its own copy of Strata is what `runtime start` serves from
STRATA = resolve_cli(os.environ.get("STRATA_CLI"))
# our profiles carry this prefix, so a profile the person made and named like a model is never touched
PREFIX = "omarchy-"


def profile_name(mid):
    """omarchy-<model id>, in the characters `strata profile` allows ([a-z][a-z0-9_-]{0,63})."""
    return (PREFIX + re.sub(r"[^a-z0-9_-]", "-", mid.lower()))[:64]


def config_path(mid, text):
    """This tool's copy of `mid`'s run config generated as `text`: configs/<id>-<hash of text>.json.  This tool writes a
    copy once and never changes or deletes it, since a profile it cannot see (another STRATA_PROFILE_DIR) may point at
    it.  The name records what it was generated from: Strata itself rewrites a profile's run config before a start when
    a path in it names a version folder an update removed (strata_control/runtime.py _repair_config_paths), so a copy
    may no longer read as written.  The same settings again use that copy as it is; new settings make a new one."""
    return CONFIGS / f"{mid}-{hashlib.sha256(text.encode()).hexdigest()[:12]}.json"


def ours(name, source_config):
    """Whether profile `name`, pointing at `source_config`, is one this tool made: omarchy-<id> pointing at one of this
    tool's copies for that same id (configs/<id>-<hash>.json, or configs/<id>.json from before 0.3.7).  Any other
    profile is the person's."""
    p = Path(source_config or "")
    if p.parent != CONFIGS or p.suffix != ".json":
        return False
    m = re.fullmatch(r"(.+)-[0-9a-f]{12}", p.stem)
    return name in {profile_name(p.stem), profile_name(m.group(1)) if m else None}


def patched(mid, profs):
    """The copy this tool's profile for `mid` runs on, or None: the profile is not ours or not there."""
    src = ((profs or {}).get(profile_name(mid)) or {}).get("source_config")
    return Path(src) if ours(profile_name(mid), src) else None


def profiles():
    """{profile name: {"source_config", "revision"}}, as Strata lists them, or None when it does not answer."""
    d = strata_json("profile", "list")
    return {p["id"]: p for p in d.get("profiles", [])} if d.get("ok") else None


def started():
    try:
        d = json.loads(STARTED.read_text())
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def remember(key, value):
    private_dir(STARTED.parent)
    write_private(STARTED, json.dumps({**started(), key: value}) + "\n")


def mine(name, st):
    """Whether the live instance in runtime status `st` is this tool's: only one this tool started (its instance id is
    in STARTED, or, while it loads and has none yet, its host carries the marker of our last launch).  The runtime folder is shared, so one of the same name can come from a profile elsewhere
    (STRATA_PROFILE_DIR), and Strata's revision is a hash of the profile's content alone, the same for an identical
    profile in another folder: neither name nor revision tells them apart.  One started outside this tool (e.g.
    `strata runtime start --profile omarchy-<id>`) is not shown or stopped here."""
    ids = started()
    marker = ids.get(f"{name} launch")
    return (bool(st.get("instance_id")) and ids.get(name) == st["instance_id"]) or \
        (bool(marker) and launched_by(st.get("host_pid"), marker))


def launched_by(pid, marker):
    """Whether process `pid` carries this start's marker in its environment: `strata runtime start` passes its
    environment to the runtime host and the server it starts, so only the server this start launched has it."""
    try:
        return f"{LAUNCH_ENV}={marker}".encode() in Path(f"/proc/{int(pid)}/environ").read_bytes().split(b"\0")
    except (OSError, TypeError, ValueError):
        return False


def live(st):
    """Whether runtime status `st` shows a server: True, False, or None when Strata gave no state (no answer, an
    error).  None is never taken as stopped: nothing is removed or started over it."""
    state = st.get("state")
    return None if not state else state != "stopped"


def strata(*args, check=True):
    try:
        p = subprocess.run([*STRATA, *args], capture_output=True, text=True)
    except FileNotFoundError:
        p = subprocess.CompletedProcess(STRATA, 127, "", f"{STRATA[0]}: command not found (setting strataCommand)")
    if check and p.returncode != 0:
        sys.exit(f"strata {' '.join(args)} failed: {(p.stderr or p.stdout).strip()}")
    return p


def become(*args):
    """Hand the terminal over to the strata command."""
    try:
        os.execvp(STRATA[0], [*STRATA, *args])
    except OSError as e:
        sys.exit(f"{STRATA[0]}: {e.strerror}. Is Strata installed? Another place: the plugin's setting strataCommand.")


def strata_json(*args):
    out = strata(*args, "--json", check=False).stdout
    try:
        return json.loads(out)
    except ValueError:
        return {}


def with_variants(found):
    """The installed models plus their variants: a patches.json entry with "base": "<installed id>" is a model of its
    own (its key is the id) that starts from that model's config, e.g. the same weights with a shorter context.  None
    while the file has a mistake (Apply names it), and none whose profile name an installed model already has."""
    try:
        patches = json.loads(PATCHES.read_text()) if PATCHES.exists() else {}
    except (OSError, ValueError):
        return found
    if patch_problems(patches):
        return found
    by_id, taken = {m["id"]: m for m in found}, {profile_name(m["id"]) for m in found}
    return found + [{**by_id[p["base"]], "id": key, "base": p["base"]} for key, p in patches.items()
                    if p.get("base") in by_id and profile_name(key) not in taken]


def models():
    return with_variants(strata_json("models", "list", "--installed").get("models", []))


def models_or_error():
    """(models, None), or ([], why) when the strata command does not answer: for the plugin to show."""
    p = strata("models", "list", "--installed", "--json", check=False)
    try:
        return with_variants(json.loads(p.stdout).get("models", [])), None
    except ValueError:
        lines = (p.stderr or p.stdout).strip().splitlines()
        return [], lines[-1] if lines else f"no answer from: {' '.join(STRATA)} models list"


def load_patches():
    if not PATCHES.exists():
        return {}
    try:
        patches = json.loads(PATCHES.read_text())
    except ValueError as e:
        sys.exit(f"{PATCHES}: {e}")
    problems = patch_problems(patches)
    if problems:
        sys.exit(f"{PATCHES}: nothing applied:\n  " + "\n  ".join(problems))
    return patches


PARTS = ("args", "env", "set", "profile")
PROFILE_KEYS = ("host", "port", "parallel", "batch_groups", "max_queue", "queue_timeout", "offline", "batch_telemetry")


def patch_problems(patches):
    """What is wrong with patches.json, as lines for the person; a typo would otherwise do nothing, silently."""
    if not isinstance(patches, dict):
        return ["the file must be an object: {\"model-id\": {\"args\": {...}}, ...}"]
    out, variants = [], {}
    for globs, patch in patches.items():
        if not isinstance(patch, dict):
            out.append(f'"{globs}": must be an object with {", ".join(PARTS)}')
            continue
        for part, body in patch.items():
            where = f'"{globs}" → "{part}"'
            if part == "base":
                # the key becomes a model id, so a file name and a profile name too
                if not isinstance(body, str) or not body:
                    out.append(f'{where}: must be the id of an installed model')
                elif not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", globs):
                    out.append(f'"{globs}": with "base" the key is a new model id: letters, digits, ".", "_" and "-" only')
                elif profile_name(globs) in (profile_name(body), *variants):
                    out.append(f'"{globs}": too like "{variants.get(profile_name(globs), body)}": both would be the '
                               f'Strata profile {profile_name(globs)}; use a shorter or different id')
                else:
                    variants[profile_name(globs)] = globs
            elif part not in PARTS:
                out.append(f"{where}: unknown, use {', '.join(PARTS)}")
            elif not isinstance(body, dict):
                out.append(f'{where}: must be an object, e.g. {{"--flag": "value"}}' if part == "args"
                           else f"{where}: must be an object")
            elif part == "args":
                out += [f'{where} → "{f}": a flag starts with -' for f in body if not f.startswith("-")]
                out += [f'{where} → "{f}": use a string, number, true, false or null'
                        for f, v in body.items() if isinstance(v, (list, dict))]
            elif part == "env":
                out += [f'{where} → "{k}": use a string, number or null'
                        for k, v in body.items() if isinstance(v, (list, dict, bool))]
            elif part == "profile":
                out += [f'{where} → "{k}": unknown, use {", ".join(PROFILE_KEYS)}' for k in body if k not in PROFILE_KEYS]
    return out


def set_flag(args, flag, value):
    i = args.index(flag) if flag in args else -1
    has_value = i >= 0 and i + 1 < len(args) and not args[i + 1].startswith("--")
    if value is None or value is False:
        if i >= 0:
            del args[i:i + (2 if has_value else 1)]
    elif value is True:
        if i < 0:
            args.append(flag)
    elif i < 0:
        args += [flag, str(value)]
    elif has_value:
        args[i + 1] = str(value)
    else:
        args.insert(i + 1, str(value))


def patch_config(cfg, patch):
    for key in ("args", "args_written"):  # setup keeps both lists; patch them alike
        if isinstance(cfg.get(key), list):
            for flag, value in patch.get("args", {}).items():
                set_flag(cfg[key], flag, value)
    # Strata's own hand-set options (strata_control/user_args.py) go over "args" at every start: a flag there would
    # undo the patch, so it is changed there too
    if isinstance(cfg.get("user_args"), list):
        for flag, value in patch.get("args", {}).items():
            if flag in cfg["user_args"]:
                set_flag(cfg["user_args"], flag, value)
    if patch.get("env"):
        env = cfg.setdefault("env", {})
        for k, v in patch["env"].items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = str(v)
    for k, v in patch.get("set", {}).items():
        if v is None:
            cfg.pop(k, None)
        else:
            cfg[k] = v


def write_private(path, text):
    """Write text for the owner only (0600), atomically: a run config can hold Strata's api_key."""
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.unlink(missing_ok=True)
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        f.write(text)
    os.replace(tmp, path)


def private_dir(path):
    """Create path for the owner only (0700), and tighten it if an older version made it readable."""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)


def matching(patches, model_id):
    return [p for globs, p in patches.items()
            if any(fnmatch.fnmatch(model_id, g.strip()) for g in globs.split(","))]


def apply(ids=None):
    """Rebuild the patched configs and our profiles; returns the ids whose profile is ours to start."""
    patches = load_patches()
    ready = set()
    private_dir(CONFIGS)
    profs = profiles()
    if profs is None:
        sys.exit("strata profile list gave no answer: nothing applied")
    for m in models():
        mid = m["id"]
        if ids and mid not in ids:
            continue
        cfg = json.loads(Path(m["source_config"]).read_text())
        overrides = {}
        for p in matching(patches, mid):
            patch_config(cfg, p)
            overrides.update(p.get("profile", {}))
        new = json.dumps(cfg, indent=1) + "\n"
        out = config_path(mid, new)
        changed = not out.exists()
        if changed:
            write_private(out, new)             # a new file: an existing copy is never rewritten

        name = profile_name(mid)
        cur = (strata_json("profile", "show", name).get("profile") or profs[name]) if name in profs else None
        if cur is not None and not ours(name, cur.get("source_config")):
            print(f"{mid}: profile {name} points at {cur.get('source_config')}, not at this tool's copy: "
                  f"left alone (rename or remove that profile to use {mid} here)")
            continue
        if cur is None:
            strata("profile", "create", name, "--from-config", str(out), "--quiet")
        elif cur.get("source_config") != str(out):
            strata("profile", "use-config", name, "--from-config", str(out), "--quiet")
        want = {k: v for k, v in overrides.items() if (cur or {}).get("overrides", {}).get(k) != v}
        if want:
            strata("profile", "set", name, "--quiet",
                   *(f"{k}={json.dumps(v) if isinstance(v, bool) else v}" for k, v in want.items()))
        ready.add(mid)
        print(f"{mid}: {'patched' if changed or want else 'unchanged'} ({len(matching(patches, mid))} patches)")
    return ready


def with_context(patches, mid, size):
    """`patches` with --max-context `size` in the entry for exactly `mid` (made at the end when missing); None takes the
    flag out, and the entry too when nothing else is in it."""
    new = json.loads(json.dumps(patches))
    args = new.setdefault(mid, {}).setdefault("args", {})
    if size is None:
        args.pop("--max-context", None)
    else:
        args["--max-context"] = str(size)
    if not args:
        del new[mid]["args"]
    if not new[mid]:
        del new[mid]
    return new


def set_context(mid, size):
    """The popup's context picker: one value in patches.json, then apply.  The file is the person's: what it says stays,
    in its order and indent, and the version before is kept as patches.json.bak."""
    m = next((m for m in models() if m["id"] == mid), None)
    if not m:
        load_patches()                          # a mistake there hides the variants: name it instead
        sys.exit(f"unknown model {mid}")
    if size != "default" and not (size.isascii() and size.isdigit() and 1024 <= int(size) <= 2**24):
        sys.exit(f"{size}: not a context size in tokens")
    tokens = None if size == "default" else int(size)
    patches = load_patches()
    new = with_context(patches, mid, tokens)
    cfg = json.loads(Path(m["source_config"]).read_text())
    for p in matching(new, mid):
        patch_config(cfg, p)
    now = flag_value([*(cfg.get("args") or []), *(cfg.get("user_args") or [])], "--max-context")
    if tokens and now != str(tokens):
        sys.exit(f"{mid}: nothing changed: another entry in {PATCHES} that comes after \"{mid}\" (or its \"user_args\") "
                 f"sets --max-context to {now}. Change it there with Edit.")
    if new != patches:
        old = PATCHES.read_text() if PATCHES.exists() else ""
        indent = re.search(r"^([ \t]+)\S", old, re.M)
        CONF.mkdir(parents=True, exist_ok=True)
        target = PATCHES.resolve()              # a link into someone's dotfiles stays a link
        if old:
            write_private(target.with_name(target.name + ".bak"), old)
        write_private(target, json.dumps(new, indent=indent[1] if indent else 2, ensure_ascii=False) + "\n")
    if mid not in apply([mid]):
        sys.exit(1)
    print(f"{mid}: context {now or 'as Strata has it'}, from its next start")


def status(mid, profs, poll=False):
    """The runtime status of this tool's profile for `mid`; {} when it is stopped or the profile is not ours.
    `profs` is profiles(): Strata's own list, so the profile checked is the one a stop by name reaches.  Idle stop and
    the model list go through here, so a profile of the person's is never reported, measured or stopped.  With `poll`
    (the bar asks every few seconds) a profile with no runtime record is taken as stopped without asking Strata."""
    name = profile_name(mid)
    prof = (profs or {}).get(name)
    if not prof or not ours(name, prof.get("source_config")):
        return {}
    if poll and not (RUNTIME / f"{name}.json").exists():
        return {}
    st = strata_json("runtime", "status", "--profile", name)
    return st if mine(name, st) else {}


def stop():
    """Stop every running profile of this tool's, as Strata lists them."""
    profs = profiles()
    if profs is None:
        sys.exit("strata profile list gave no answer: nothing stopped")
    for name, prof in sorted(profs.items()):
        if not ours(name, prof.get("source_config")):
            continue
        st = strata_json("runtime", "status", "--profile", name)
        if live(st) is None:
            print(f"{name}: Strata gave no runtime status: left alone", flush=True)
        elif live(st) and mine(name, st):
            print(f"stopping {name.removeprefix(PREFIX)} ...", flush=True)
            stop_exact(name, st)
        elif live(st) and st.get("state") != "stale":
            print(f"{name}: a server of this name runs that this tool did not start: left alone", flush=True)


def idle_seconds(snap, now):
    """Seconds since the server last did something (booted, or a request came or ended); None while it works or when
    the snapshot says nothing about it."""
    work = snap.get("work") or {}
    if work.get("active") or work.get("queued"):
        return None
    times = [(snap.get("instance") or {}).get("boot_time") or 0]
    times += [e.get("at") or 0 for e in (snap.get("activity") or {}).get("events") or []]
    times += [(r.get("time") or 0) + (r.get("duration_s") or 0) for r in snap.get("recent") or []]
    return now - max(times) if max(times) > 0 else None


def idle_stop(minutes):
    profs = profiles()
    for m in models():
        st = status(m["id"], profs)
        if st.get("state") != "ready":
            continue
        snap = strata_json("status").get("snapshot") or {}
        if (snap.get("instance") or {}).get("id") != st.get("instance_id"):
            return                              # the snapshot is of another server than ours: leave it
        idle = idle_seconds(snap, time.time())
        if idle is not None and idle >= minutes * 60 and stop_exact(profile_name(m["id"]), st):
            print(f"{m['id']}: stopped after {round(idle / 60)} min without a request", flush=True)
        return


def autostart_due():
    """Print "yes" when the bar may start a model by itself: the first time this is asked since login, and only when no
    Strata profile has a live server.  The bar asks each time it loads (every monitor, also one that comes back after
    standby, shell restart or plugin update), so the first call leaves a mark in $XDG_RUNTIME_DIR: the person's own
    folder, emptied some seconds after logout.  The mark names the Hyprland session, which lock, standby and hibernate
    keep and a new login replaces, also a quick one.  Its sticky bit keeps cleaners off it (XDG Base Directory spec)."""
    folder = os.environ.get("XDG_RUNTIME_DIR")
    if not folder:
        return                                  # nowhere to remember it: never start twice
    session = re.sub(r"[^A-Za-z0-9_-]", "", os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", ""))
    try:
        os.close(os.open(Path(folder) / f"strata-control-login-{session}", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o1600))
    except OSError:
        return                                  # asked before (or the mark cannot be made)
    for name in profiles() or {}:
        st = strata_json("runtime", "status", "--profile", name)
        if live(st) is not False and st.get("state") != "stale":     # stale: what a shutdown with a model running leaves
            return
    print("yes")


def image_prompts_private(root):
    """Does the Strata code in `root` hand image prompts to sd-cli in a file (--prompt-file, Niko1221/Strata#4204)?
    Before that fix they went on sd-cli's command line, where every local account can read them (#4202).
    Checked in the code, not by version number."""
    try:
        return "--prompt-file" in (Path(root) / "serve" / "images.py").read_text()
    except (OSError, TypeError):
        return False


def web_sends_links(root):
    """Does the web page in `root` send a question from a /?q=... link by itself?  Any page can link there, and the
    request carries the browser's saved API key and the MCP tools turned on in it.  Fixed when the page only fills in
    the question (Niko1221/Strata#4221).  Checked in the code; a page that cannot be read counts as sending."""
    try:
        js = (Path(root) / "serve" / "web" / "app.js").read_text()
    except (OSError, TypeError):
        return True
    return any(("startQuestion" in line or 'get("q")' in line) and "send(" in line for line in js.splitlines())


def proc_python(pid):
    """(interpreter, environment) of process `pid`, or None: the interpreter as it was started (a venv's python, not
    the binary it links to), else the executable."""
    try:
        argv0 = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")[0].decode()
        exe = argv0 if os.path.isabs(argv0) else os.readlink(f"/proc/{pid}/exe")
        env = dict(kv.split("=", 1) for kv in Path(f"/proc/{pid}/environ").read_bytes().decode(errors="replace")
                   .split("\0") if "=" in kv)
    except OSError:
        return None
    return exe, env


def pillow_version(exe, env, root):
    """Pillow's version, or "none", in interpreter `exe`, asked with environment `env` in folder `root`; None when
    it cannot be asked."""
    code = "try:\n import PIL\nexcept ImportError:\n print('none')\nelse:\n print(PIL.__version__)"
    try:
        out = subprocess.run([exe, "-c", code], cwd=root, env=env, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return (out.stdout.strip() or None) if out.returncode == 0 else None


def launch_python():
    """(interpreter, environment, folder) that `strata runtime start` will serve with, or None, found before
    anything is started.  The strata launcher ends in `exec "$PY" "$APP/strata.py"`, and the runtime starts its
    host and the server on that same interpreter (sys.executable) in that folder (strata_control/runtime.py: ROOT,
    cwd=ROOT).  So a short `runtime status` call shows both: once it runs as $PY, its command line is
    [$PY, $APP/strata.py, ...] and its environment is the one the server inherits."""
    try:
        p = subprocess.Popen([*STRATA, "runtime", "status", "--json"], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return None
    try:
        while p.poll() is None:
            try:
                argv = Path(f"/proc/{p.pid}/cmdline").read_bytes().split(b"\0")
            except OSError:
                return None
            if len(argv) > 1 and argv[1].endswith(b"/strata.py"):
                py = proc_python(p.pid)
                if py is None:
                    return None
                return (*py, os.path.realpath(os.path.dirname(argv[1].decode())))
            time.sleep(0.001)
        return None
    finally:
        p.kill()
        p.wait()


def bridge(will, action, name, params, **popen):
    """A request to Strata's management bridge (`python -m strata_control.management`: one JSON request on stdin, one
    answer on stdout; Strata's docs/MANAGEMENT_PROTOCOL.md), run on the interpreter, environment and folder `strata`
    serves with (`will`, from launch_python()).  With `popen`, the started process (its answer is read when it ends);
    else the answer, {} when there is none."""
    request = json.dumps({"schema_version": 1, "action": action, "profile": name, "params": params})
    if popen:
        p = subprocess.Popen([will[0], "-m", "strata_control.management"], cwd=will[2], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, text=True, **{"env": will[1], **popen})
        p.stdin.write(request)
        p.stdin.close()
        return p
    r = subprocess.run([will[0], "-m", "strata_control.management"], cwd=will[2], env=will[1], input=request,
                       capture_output=True, text=True)
    try:
        return json.loads(r.stdout)
    except ValueError:
        return {}


def start_plan(name, will):
    """(profile revision, source digest, run config) of what Strata would start for `name`, from its own start plan
    (runtime.start.plan): the start is pinned to both (runtime.start: if_profile_revision, if_source_sha256), so Strata
    starts exactly the profile and the bytes that were checked, also when it starts again on another engine (#5400).
    Raises ValueError with the reason when there is no such plan."""
    plan = bridge(will, "runtime.start.plan", name, {"shutdown_timeout_s": 30}).get("plan") or {}
    launch = plan.get("launch") or {}
    rev, digest, src = launch.get("profile_revision"), plan.get("source_sha256"), launch.get("source_config")
    if not (isinstance(rev, str) and isinstance(digest, str) and isinstance(src, str)):
        raise ValueError("Strata gave no start plan with the profile revision and the run config's digest "
                         "(strata_control.management runtime.start.plan).")
    if not ours(name, src):
        raise ValueError(f"Strata would start {src}, not this tool's copy.")
    body = Path(src).read_bytes()
    if hashlib.sha256(body).hexdigest() != digest:
        raise ValueError("its run config changed while it was checked; start it again.")
    return rev, digest, json.loads(body)


def pillow_safe(version):
    """Pillow before 13.0.0 has known image-decoding vulnerabilities (GHSA-78g4-xqwv-q3g8, ...); without Pillow,
    Strata decodes no formats beyond what its picture reader reads itself."""
    if version == "none":
        return True
    m = re.match(r"(\d+)\.", version or "")
    return bool(m) and int(m.group(1)) >= 13


def stop_exact(name, st, wait="60"):
    """Stop the server that status answer `st` describes and no other: Strata refuses (instance_changed_after_stop_plan)
    when the profile's owner or instance is no longer the one checked (--if-owner-id, --if-instance-id).  With no id
    to pin, nothing is stopped.  True when it stopped."""
    ids = [a for k, flag in (("owner_id", "--if-owner-id"), ("instance_id", "--if-instance-id")) if st.get(k)
           for a in (flag, st[k])]
    if not ids:
        print(f"{name}: Strata named no owner or instance to stop: left alone", flush=True)
        return False
    p = strata("runtime", "stop", "--profile", name, "--wait", wait, *ids, check=False)
    if p.returncode != 0:
        print(f"{name}: not stopped, it is not the server that was checked any more: "
              f"{(p.stderr or p.stdout).strip()}", flush=True)
    return p.returncode == 0


def launched(name, p, marker, done=frozenset(), limit=LAUNCH_LIMIT):
    """Follow the start `p` (`strata runtime start` with `marker` in its environment) until a server of this launch
    exists whose owner host is not in `done` (the owners already checked).  One start can create more than one owner:
    when a start on an engine an update brought fails, Strata stops that host and starts the profile again on the
    previous engine, in the same command (strata_control/runtime.py start, #5400).  Every host it creates inherits
    the marker, and so does its server.  Returns (status, (pid, folder) of that server); or ({"owner_id": an owner of
    this launch to stop}, None) when `limit` seconds passed (then `p` is killed, so it starts nothing more); or ({}, None)
    when `p` has ended and no host of this launch is left to wait for.  Never by a timer alone: it follows as long as
    `p` runs or a host of this launch not in `done` runs."""
    deadline = time.monotonic() + limit
    def new_host(st):
        return launched_by(st.get("host_pid"), marker) and bool(st.get("owner_id")) and st["owner_id"] not in done
    while True:
        ended = p.poll() is not None            # before the status: p ends only after its host's state is written
        st = strata_json("runtime", "status", "--profile", name)
        if new_host(st) and launched_by(st.get("child_pid"), marker):
            try:
                return st, (int(st["child_pid"]), os.readlink(f"/proc/{int(st['child_pid'])}/cwd"))
            except (ValueError, OSError):
                pass
        if ended and live(st) is not None and not new_host(st):
            return {}, None                                  # the start ended and none of its hosts is starting
        if time.monotonic() > deadline:
            p.kill()
            p.wait()
            for _ in range(100):                             # a host p spawned just before may still write its state
                st = strata_json("runtime", "status", "--profile", name)
                if new_host(st):
                    return {"owner_id": st["owner_id"]}, None
                time.sleep(0.1)
            return {}, None
        time.sleep(0.05)


def refusals(cfg, python, root):
    """Why a model with run config `cfg` must not be served by the Strata code in `root` on `python` (interpreter,
    environment; None when unknown)."""
    why = []
    if web_sends_links(root):
        why.append(f"Strata's web page ({root}/serve/web/app.js) sends a question from a /?q=... link by itself, with "
                   "the browser's saved API key and MCP tools, so any link can run a request. Use a Strata whose page "
                   "only fills in the question (Niko1221/Strata#4221).")
    if cfg.get("vision"):
        exe = python[0] if python else None
        version = pillow_version(*python, root) if python else None
        if not pillow_safe(version):
            why.append(f"the picture reader is on, and the Python that runs the server ({exe or 'unknown'}) has Pillow "
                       f"{version or '(could not tell)'}, which has known image-decoding vulnerabilities "
                       "(GHSA-78g4-xqwv-q3g8). Update Pillow there to 13.0.0 or newer, or turn the picture reader off "
                       "for this model: \"set\": {\"vision\": null} in patches.json.")
    if cfg.get("images") and not image_prompts_private(root):
        why.append("image generation is on (\"images\" in the run config), and this Strata passes image prompts to "
                   "sd-cli on its command line, where other local accounts can read them. Use a Strata with the fix "
                   "(Niko1221/Strata#4204), or turn image generation off (setup --images no).")
    return why


def signal_server(pid, sig):
    """Signal the server and everything it started: `strata runtime` starts it in its own session
    (strata_control/runtime.py), so its pid is its process group; otherwise just the process."""
    try:
        if os.getpgid(pid) == pid:
            os.killpg(pid, sig)
        else:
            os.kill(pid, sig)
    except ProcessLookupError:
        pass


def listening(pid):
    """Does process `pid` have a TCP socket in LISTEN state?"""
    try:
        socks = {os.readlink(f).removeprefix("socket:[").rstrip("]") for f in Path(f"/proc/{pid}/fd").iterdir()
                 if os.readlink(f).startswith("socket:[")}
    except OSError:
        return False
    for t in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            rows = Path(t).read_text().splitlines()[1:]
        except OSError:
            continue
        if any(r.split()[3] == "0A" and r.split()[9] in socks for r in rows):
            return True
    return False


def host_says(name, since):
    """(time, reason) of the last line in Strata's host log saying that the server of `name` ended on its own, when it
    is not older than `since`; else None.  Strata's status says "failed" for 10 s only, then "stopped"; the log stays."""
    try:
        lines = (RUNTIME / f"{name}.host.log").read_text(errors="replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d) .*?: the server ended on its own(?: \((.*)\))?; this host leaves", line)
        if m:
            at = time.mktime(time.strptime(m[1], "%Y-%m-%dT%H:%M:%S"))
            return (m[1], m[2] or "no reason given") if at >= int(since) else None
    return None


def crashed(mid, wait=3):
    """Print why the server of `mid` ended when nobody stopped it.  The bar asks when a ready model is gone; a stop (from
    anywhere) leaves no such line and prints nothing.  Nor is a start that failed a crash: the bar that asked for it says
    so, but another monitor's bar only sees that the model it replaced is gone.  Every monitor's bar asks: a mark per crash lets one tell it."""
    name = profile_name(mid)
    folder = os.environ.get("XDG_RUNTIME_DIR")
    if not folder:
        return
    deadline = time.monotonic() + wait          # the host writes its line up to a second after the server is gone
    while True:
        try:
            since = STARTED.stat().st_mtime     # written when the last start became ready
        except OSError:
            return
        ids = started()                         # read each time: a restart may begin while this waits
        if ids.get(f"{name} launch") != ids.get(f"{name} ready", ids.get(f"{name} launch")):   # no "ready": from before 0.3.21
            return
        if found := host_says(name, since):
            break
        if strata_json("runtime", "status", "--profile", name).get("state") == "stale":
            found = (str(int(since)), "Strata's host process for it was killed")
            break
        if time.monotonic() > deadline:
            return
        time.sleep(0.5)
    try:
        os.close(os.open(Path(folder) / f"strata-control-crash-{name}-{found[0]}", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except OSError:
        return                                  # told before
    print(f"The server ended on its own: {found[1]}")


def failed(p):
    """Wait for the start `p` (a bridge process) and say why it did not start; its exit code (1 when it has none)."""
    rc = p.wait()
    try:
        answer = json.loads(p.stdout.read() or "{}")
    except (ValueError, OSError):
        answer = {}
    if answer.get("error"):
        print(f"not started: {answer['error']}", flush=True)
    return rc or 1


class Quiet:
    """A stream that may lose its reader: the shell that asked for a start can be gone before it ends."""
    def __init__(self, stream):
        self.stream = stream
    def write(self, text):
        try:
            return self.stream.write(text)
        except OSError:
            return len(text)
    def flush(self):
        try:
            self.stream.flush()
        except OSError:
            pass


def start_apart(mid):
    """start() in a session of its own; returns its exit code.  A shell restart kills the process the bar started, and
    a start must not end half way: its server would run without the last checks, or stay frozen by them."""
    try:
        return subprocess.run([sys.executable, __file__, "start-here", mid], start_new_session=True).returncode
    except KeyboardInterrupt:
        sys.exit(f"{mid} goes on starting in the background; to end it: strata-profiles stop")


def start(mid):
    if mid not in {m["id"] for m in models()}:
        load_patches()                          # a mistake there hides the variants: name it instead
        sys.exit(f"unknown model {mid}; known: {' '.join(m['id'] for m in models())}")
    if mid not in apply([mid]):
        sys.exit(f"{mid} not started: its profile {profile_name(mid)} is not this tool's (see above)")
    name = profile_name(mid)
    if patched(mid, profiles()) is None:
        sys.exit(f"{mid} not started: Strata did not list this tool's profile {name}")
    # Checked before anything starts, on the Python and the Strata folder the server will run on, and on the exact
    # profile and run config bytes Strata plans to start (start_plan): a server that would fail never exists, and the
    # running model is left alone.
    try:
        will = launch_python()
        if will:
            rev, digest, cfg = start_plan(name, will)
            why = refusals(cfg, will[:2], will[2])
        else:
            why = [f"could not tell which Python and Strata folder would serve it (from: {' '.join(STRATA)} "
                   "runtime status)."]
    except Exception as e:                      # a check that cannot run is a refusal
        why = [f"the safety checks failed: {e}"]
    if why:
        sys.exit(f"{mid} not started, because\n- " + "\n- ".join(why) + "\nSee Privacy in the plugin's README.")
    stop()
    st = strata_json("runtime", "status", "--profile", name)
    now = live(st)
    if now is None:
        sys.exit(f"{mid} not started: Strata gave no runtime status for {name}")
    # A stale record (its host was killed, e.g. by a session restart) is no server: Strata's start clears it once the
    # old server has exited, and refuses while it is still there; it never ends one.
    if now and st.get("state") != "stale":
        sys.exit(f"{mid} not started: a server named {name} runs that this tool did not start (from the command line, "
                 "or from a profile in another STRATA_PROFILE_DIR); it is left alone")
    marker = uuid.uuid4().hex
    remember(f"{name} launch", marker)          # ours from its first moment: shown and stoppable while it loads
    print(f"starting {mid}, loading can take a few minutes ...", flush=True)
    # Started through Strata's management bridge, not `strata runtime start`: only the bridge takes the checked
    # revision and digest, and Strata refuses the start (profile_changed_after_start_plan,
    # source_changed_after_start_plan) when either changed, before journaling and again in the owner host before the
    # engine launches; the server proves it loaded those bytes (launch attestation).
    p = bridge(will, "runtime.start", name, {"wait_s": 600, "shutdown_timeout_s": 30, "if_profile_revision": rev,
                                             "if_source_sha256": digest}, env={**will[1], LAUNCH_ENV: marker})
    # The same checks again on the process that actually serves, in case it is not what launch_python() saw.  The
    # moment it exists it is frozen (SIGSTOP on its process group: the server, its engine and picture reader), so it
    # takes no request while they run; it continues only when they pass, else it is killed.  One already listening on
    # its port is refused too.  launched() follows this launch for as long as Strata runs it.
    done = set()                                # owners of this launch whose server was checked
    while True:
        st, proc = launched(name, p, marker, done)
        if proc is None and not st.get("owner_id"):
            sys.exit(failed(p))                 # no (other) server of this launch exists: nothing unchecked serves
        if proc:
            signal_server(proc[0], signal.SIGSTOP)
            try:
                why = refusals(cfg, proc_python(proc[0]), proc[1])
                if listening(proc[0]):
                    why.append("the server opened its port before it could be checked.")
            except Exception as e:              # a check that cannot run is a refusal
                why = [f"the safety checks failed: {e}"]
        else:
            why = ["the server process to check could not be found."]
        if why:
            print(f"stopping {mid} ...", flush=True)
            p.kill()                            # first: a start that saw its server fail could start it again
            p.wait()
            if proc:
                signal_server(proc[0], signal.SIGKILL)   # frozen, it could not drain for `runtime stop`
            stop_exact(name, {"owner_id": st["owner_id"]})   # this owner only (no instance id yet while starting)
            now = strata_json("runtime", "status", "--profile", name)
            gone = now.get("state") == "stopped" or (live(now) is not None and now.get("owner_id") != st["owner_id"])
            sys.exit(f"{mid} {'stopped' if gone else 'NOT stopped (' + now.get('state', 'unknown') + ')'}, because\n- "
                     + "\n- ".join(why) + "\nSee Privacy in the plugin's README.")
        signal_server(proc[0], signal.SIGCONT)
        done.add(st["owner_id"])
        deadline = time.monotonic() + LAUNCH_LIMIT
        while True:                             # also after `strata runtime start` stopped waiting (exit 8)
            now = strata_json("runtime", "status", "--profile", name)
            if now.get("owner_id") == st["owner_id"] and now.get("state") in ("ready", "failed"):
                break
            if live(now) is not None and now.get("owner_id") != st["owner_id"]:
                break                           # that owner has ended
            if time.monotonic() > deadline:
                p.kill()
                p.wait()
                stop_exact(name, {"owner_id": st["owner_id"]})
                sys.exit(f"{mid} did not become ready in {LAUNCH_LIMIT // 60} min: stopped")
            time.sleep(0.5)
        inst = now.get("instance_id")
        if now.get("state") == "ready" and inst and now.get("owner_id") == st["owner_id"] and now.get("child_pid") == proc[0]:
            remember(name, inst)                # the one it launched
            remember(f"{name} ready", marker)   # from here on its end is a crash, not a failed start
            p.wait()
            print(f"{name}: ready  instance {inst}  {now.get('api_url', '')}", flush=True)
            sys.exit(0)
        # that owner failed or ended: the same start may run the profile again under a new owner; launched() follows it


def measured(root_pid):
    """VRAM and RAM in GB that the server process and its children (the engine, the picture reader) use now.
    VRAM: ROCm's per-process counters (/sys/class/kfd), else nvidia-smi; None when neither answers."""
    pids, parent = {int(root_pid)}, {}
    for st in Path("/proc").glob("[0-9]*/stat"):
        try:
            f = st.read_text().rsplit(")", 1)[1].split()
            parent[int(st.parent.name)] = int(f[1])
        except (OSError, IndexError, ValueError):
            pass
    changed = True
    while changed:   # every descendant of root_pid
        new = {p for p, pp in parent.items() if pp in pids} - pids
        pids |= new
        changed = bool(new)
    ram = 0
    for p in pids:
        try:
            ram += next(int(l.split()[1]) for l in open(f"/proc/{p}/status") if l.startswith("VmRSS:")) * 1024
        except (OSError, StopIteration):
            pass
    vram = None
    kfd = Path("/sys/class/kfd/kfd/proc")
    if kfd.is_dir():
        vram = sum(int(f.read_text()) for p in pids for f in (kfd / str(p)).glob("vram_*")) or None
    if vram is None:
        try:
            out = subprocess.run(["nvidia-smi", "--query-compute-apps=pid,used_memory", "--format=csv,noheader,nounits"],
                                 capture_output=True, text=True, timeout=3).stdout
            vram = sum(int(m) for pid, m in (l.split(",") for l in out.splitlines() if l.strip()) if int(pid) in pids) * 2**20 or None
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
    return {"vram_used_gb": round(vram / 2**30, 1) if vram else None, "ram_used_gb": round(ram / 2**30, 1)}


def yours(patches, mid):
    """What the person's settings change for this model: the flags, variables, config keys and serving settings named.
    The most specific entries (last in the file) come first: a row has room for few, and "*" is the same on every row."""
    names = []
    for p in reversed(matching(patches, mid)):
        for part in PARTS:
            names += [k for k in p.get(part) or {} if k not in names]
    return names


def info():
    found, error = models_or_error()
    out = {"patches": str(PATCHES), "models": [], "error": error}
    try:
        patches = load_patches()
    except SystemExit:
        patches = {}                            # a broken file: no marks, Apply names the mistakes
    profs = profiles()
    for m in found:
        mid = m["id"]
        st = status(mid, profs, poll=True)
        log = RUNTIME / f"{profile_name(mid)}.server.log"
        entry = {"id": mid, "name": m.get("name", mid), "context": live_context(m, patched(mid, profs)),
                 "status": m.get("component_status", ""), "state": st.get("state", "stopped"), "url": st.get("api_url", ""),
                 "log": str(log), "log_time": log.stat().st_mtime if log.exists() else 0, "yours": yours(patches, mid)}
        if st.get("child_pid") and entry["state"] != "stopped":
            entry.update(measured(st["child_pid"]))
        out["models"].append(entry)
    print(json.dumps(out))


def size_gb(path):
    p = Path(path)
    if p.is_file():
        return p.stat().st_size / 2**30
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) / 2**30


def live_args(model, cfg=None):
    """The engine flags the model starts with, from our patched copy `cfg` when there is one, else from its installed
    config.  Strata applies "user_args" over "args" at every start, so for a flag in both the last one counts."""
    try:
        c = json.loads((cfg or Path(model["source_config"])).read_text())
    except (OSError, ValueError, KeyError):
        return []
    lists = [c.get("args"), c.get("user_args")] if isinstance(c, dict) else []
    return [a for part in lists if isinstance(part, list) for a in part]


def flag_value(args, flag):
    """The value of the last `flag` in `args`, or None."""
    return next((args[i + 1] for i in range(len(args) - 2, -1, -1) if args[i] == flag), None)


def live_context(model, cfg=None):
    """--max-context as the model starts; `strata models list` reports the installed config's, not the patched one."""
    try:
        return int(flag_value(live_args(model, cfg), "--max-context"))
    except (TypeError, ValueError):
        return model.get("context_tokens")


def usable_vram(model, vram, dense_gb, cfg=None):
    """The card as the model's own headroom settings leave it, for Strata's fit (`cfg`: our copy, if any)."""
    args = live_args(model, cfg)
    def flag(name):
        try:
            return float(flag_value(args, name))
        except (TypeError, ValueError):
            return None
    reserve, cap = flag("--vram-reserve-mib"), flag("--expert-vram")
    if reserve is not None:
        vram = max(0.0, vram - reserve / 1024)
    if cap is not None:
        vram = min(vram, dense_gb + cap)
    return vram


def details():
    """Slower than info, for when the popup opens: version, and per model its size and where it sits in memory.

    The memory split is Strata's own: setup's catalog through `strata launch`'s fit (strata_cli/launch/catalog.py),
    read from the install folder's sources. A model the catalog does not know gets the same formula on the size
    of its GGUF weights, marked as an estimate. Both count a 32K cache; longer contexts need more.
    The headroom set in the config the profile starts (the patched copy) counts too: --vram-reserve-mib makes the
    card smaller, --expert-vram caps the experts' share (the q36 engine fills the card up to it).
    """
    listing = strata_json("models", "list", "--installed")
    profs = profiles()
    version = strata("--version", check=False).stdout.split("(")[0].strip()
    root = listing.get("install_dir", "")
    catalog, rows, vram, ram = None, {}, 0.0, None
    try:
        sys.path.insert(0, root)
        from strata_cli.launch import catalog
        cat = catalog.Catalog(src=root)
        hw = cat.hardware()
        ram, vram = hw.get("ram_gb"), cat.computer().main_vram_gb
        rows = {r.id: r for r in cat.rows(hw) if r.installed}
    except Exception:
        pass  # no catalog in this install: sizes only

    out = {"version": version, "install_dir": root, "ram_gb": ram, "vram_gb": vram, "models": {}}
    for m in with_variants(listing.get("models", [])):
        base = m.get("base", m["id"])           # a variant runs its base's files
        comps = strata_json("models", "inspect", base).get("components", {}).get("components", [])
        paths = {c["path"] for c in comps if c.get("path") and Path(c["path"]).exists()}
        weights = sum(size_gb(p) for p in {c["path"] for c in comps if c.get("name") == "native"} & paths)
        d = {"model_gb": round(weights, 1), "disk_gb": round(sum(size_gb(p) for p in paths), 1)}
        r = rows.get(base)
        try:                                    # what Strata offers for it; the sizes all its engines take, if it does not say
            d["contexts"] = [c for c in cat.contexts_for(r.family, r.model) if c >= 16384]
        except Exception:
            d["contexts"] = [32768, 65536, 131072, 262144]
        if catalog and ram:
            f = catalog.fit_on({"memory_gb": r.memory_gb if r else round(weights, 1)}, ram, usable_vram(m, vram, catalog.DENSE_GB, patched(m["id"], profs)))
            d.update(memory_gb=f["memoryGb"], vram_gb=f["vramUseGb"], ram_gb=f["ramUseGb"], spill_gb=f["spillGb"], estimate=not r)
        out["models"][m["id"]] = d
    print(json.dumps(out))


def model_disk():
    """The drive holding the running model's weights (whole disk, e.g. nvme0n1), or None when nothing runs.
    findmnt/lsblk instead of st_dev, which is an anonymous device on btrfs; without them (util-linux) None."""
    profs = profiles()
    for m in models():
        mid = m["id"]
        cfg = patched(mid, profs)
        if cfg is None or not cfg.exists() or status(mid, profs, poll=True).get("state", "stopped") == "stopped":
            continue
        args = json.loads(cfg.read_text()).get("args", [])
        weights = args[args.index("--native") + 1] if "--native" in args else None
        if not weights:
            return None
        try:
            src = subprocess.run(["findmnt", "-no", "SOURCE", "-T", weights], capture_output=True, text=True).stdout
            src = src.strip().split("[")[0]
            disk = subprocess.run(["lsblk", "-sno", "NAME,TYPE", src], capture_output=True, text=True).stdout.split("\n")
        except FileNotFoundError:
            return None
        return next((l.split()[0].lstrip("└─├│ ") for l in disk if l.endswith("disk")), None)
    return None


def cpu_sample(seconds=0.25, disk=None):
    """CPU use, package power and temperature over a short window: /proc/stat, RAPL, k10temp/coretemp.
    RAPL's energy_uj is root-only by default; power is None then (README: "CPU power").
    With `disk`, that drive's reads and busy time over the same window (/proc/diskstats) go to "disk"."""
    import time

    def diskstats():
        for line in open("/proc/diskstats"):
            f = line.split()
            if f[2] == disk:
                return int(f[5]) * 512, int(f[12])   # sectors read, ms spent doing I/O
        return None

    def stat():
        f = [int(x) for x in open("/proc/stat").readline().split()[1:]]
        return sum(f), f[3] + f[4]   # all, idle + iowait

    rapl = Path("/sys/class/powercap/intel-rapl:0")

    def energy():
        try:
            return int((rapl / "energy_uj").read_text())
        except (OSError, ValueError):
            return None

    t0, (a0, i0), e0, d0 = time.monotonic(), stat(), energy(), disk and diskstats()
    time.sleep(seconds)
    t1, (a1, i1), e1, d1 = time.monotonic(), stat(), energy(), disk and diskstats()
    power = None
    if e0 is not None and e1 is not None:
        de = e1 - e0
        if de < 0:   # the counter wrapped
            de += int((rapl / "max_energy_range_uj").read_text())
        power = round(de / 1e6 / (t1 - t0), 1)
    temp = None
    for h in Path("/sys/class/hwmon").glob("hwmon*"):
        if (h / "name").read_text().strip() in ("k10temp", "coretemp", "zenpower"):
            try:
                temp = int((h / "temp1_input").read_text()) / 1000
            except (OSError, ValueError):
                pass
            break
    name = next((l.split(":", 1)[1].strip() for l in open("/proc/cpuinfo") if l.startswith("model name")), "CPU")
    out = {"name": name, "util": round(100 * (1 - (i1 - i0) / max(1, a1 - a0))), "power": power, "temp": temp}
    if d0 and d1:
        dt = t1 - t0
        model = Path(f"/sys/block/{disk}/device/model")
        out["disk"] = {"name": disk, "model": model.read_text().strip() if model.exists() else disk,
                       "read_mbs": round((d1[0] - d0[0]) / dt / 1e6, 1), "util": min(100, round((d1[1] - d0[1]) / dt / 10))}
    return out


def connect(app=None):
    """`strata connect` for the model this tool serves: address, name and context come from the running server, since
    Strata's own defaults are those of `strata launch`.  Strata shows what it will write and asks first."""
    profs = profiles()
    m, st = next(((m, st) for m in models() for st in [status(m["id"], profs)] if st.get("state") == "ready"), (None, {}))
    if not m or not st.get("api_url"):
        sys.exit("No model is ready: start one first, then connect the app.")
    url = st["api_url"].rstrip("/")
    cfg = patched(m["id"], profs)
    snap = strata_json("status").get("snapshot") or {}
    same = (snap.get("instance") or {}).get("id") == st.get("instance_id")      # else it is another server's
    live_model = (snap.get("model") or {}) if same else {}
    name = live_model.get("id") or m.get("name") or m["id"]
    context = live_model.get("context") or live_context(m, cfg)     # the config may hold a size picked since the start
    try:
        key = json.loads(cfg.read_text()).get("api_key")
    except (OSError, ValueError, AttributeError):
        key = None
    print(f"Address  {url}/v1\nModel    {name}\nAPI key  "
          + (f'the "api_key" in {cfg}' if key else "none needed (an app that insists: any text)") + "\n", flush=True)
    if not app:
        try:
            apps = json.loads(strata("connect", "--output", "json", check=False).stdout)["harnesses"]
        except (ValueError, KeyError):
            sys.exit("This Strata has no `strata connect`: enter the address and the model in the app by hand.")
        ids = {a["title"]: a["id"] for a in apps if a.get("speaks") != "the Strata app"}     # that one connects itself
        other = "Another app: use the address above"
        try:
            p = subprocess.run(["gum", "choose", "--header", "Which app should use it?", *ids, other], stdout=subprocess.PIPE, text=True)
        except FileNotFoundError:
            sys.exit(f"strata-profiles connect APP, with one of: {' '.join(ids.values())}")
        if p.returncode != 0:
            sys.exit(130)
        app = ids.get(p.stdout.strip())
        if not app:
            return
    args = ["connect", app, "--url", url, "--model", name, "--write"]
    if context:
        args += ["--context", str(context)]
    if key:
        os.environ["STRATA_CONTROL_API_KEY"] = key      # not on the command line: other accounts could read it there
        args += ["--key-env", "STRATA_CONTROL_API_KEY"]
    become(*args)


def update_check():
    """$STRATA_UPDATE_CHECK when set (a shell command, e.g. a fork's own check), else `strata update --check` in short.
    The last line says "update available" or "up to date"; the plugin offers the update on the first."""
    cmd = os.environ.get("STRATA_UPDATE_CHECK")
    if cmd:
        sys.exit(subprocess.run(cmd, shell=True).returncode)
    d = strata_json("update", "--check")
    if not d:
        sys.exit("strata update --check gave no answer")
    found = False
    for part, label in (("engine", "engine"), ("control", "terminal")):
        x = d.get(part) or {}
        offered = x.get("offered")
        offered = offered.get("version") if isinstance(offered, dict) else offered
        print(f"{label}: installed {x.get('installed') or '-'}, offered {offered or '-'} ({x.get('status') or '?'})")
        found |= x.get("status") == "available"
    print("update available: strata update" if found else "up to date")


def clean():
    """Undo what this tool made, for removing the plugin: our profiles (stopped first) and their server logs.  Profiles
    are taken from Strata's own list; any that is not ours stays, and so does one whose state Strata does not report.
    The patched copies stay too, as does patches.json: a profile in a folder Strata does not list now (another
    STRATA_PROFILE_DIR) may run on a copy, and nothing here can see it.  The last line says how to remove them."""
    profs = profiles()
    if profs is None:
        sys.exit("strata profile list gave no answer: nothing removed")
    left = 0
    for name, prof in sorted(profs.items()):
        src = prof.get("source_config")
        if not name.startswith(PREFIX):
            continue
        if not ours(name, src):
            print(f"{name}: not this tool's, left alone")
            continue
        st = strata_json("runtime", "status", "--profile", name)
        if live(st) is None:
            print(f"{name}: Strata gave no runtime status: it and its logs are left alone")
            left += 1
            continue
        if live(st) and not mine(name, st):
            print(f"{name}: a server of this name runs that this tool did not start: it, its logs and this profile are "
                  "left alone")
            left += 1
            continue
        if live(st):
            print(f"stopping {name} ...", flush=True)
            if not stop_exact(name, st):        # another server took its place: it, its logs and this profile stay
                left += 1
                continue
        for f in (RUNTIME / f"{name}.server.log", RUNTIME / f"{name}.host.log"):
            f.unlink(missing_ok=True)
        prof = PROFILES / f"{name}.json"        # `strata profile` has no delete: the file, if it is the one Strata listed
        try:
            listed = json.loads(prof.read_text()).get("source_config") == src
        except (OSError, ValueError):
            listed = False
        if listed:
            prof.unlink()
            print(f"{name}: removed")
        else:
            print(f"{name}: stopped, but its file is not in {PROFILES}: remove it from Strata's profile folder")
    if not left:
        STARTED.unlink(missing_ok=True)
    print(f"{PATCHES} is kept: your settings")
    if CONFIGS.exists():
        print(f"The patched run configs stay in {CONFIGS}: a profile in another Strata profile folder may use them. "
              f"If none does: rm -r {shlex.quote(str(CONFIGS))}")


def edit():
    if not PATCHES.exists():
        CONF.mkdir(parents=True, exist_ok=True)
        write_private(PATCHES, "{\n}\n")
    print(PATCHES)


if __name__ == "__main__":
    cmd, rest = (sys.argv[1], sys.argv[2:]) if len(sys.argv) > 1 else ("help", [])
    if cmd == "info": info()
    elif cmd == "details": details()
    elif cmd == "status": print(json.dumps({**(strata_json("status").get("snapshot") or {}), "cpu": cpu_sample(disk=model_disk())}))
    elif cmd == "apply": apply(rest or None)
    elif cmd == "start" and len(rest) == 1: sys.exit(start_apart(rest[0]))
    elif cmd == "start-here" and len(rest) == 1:
        sys.stdout, sys.stderr = Quiet(sys.stdout), Quiet(sys.stderr)
        start(rest[0])
    elif cmd == "stop": stop()
    elif cmd == "idle-stop" and len(rest) == 1: idle_stop(float(rest[0]))
    elif cmd == "autostart-due": autostart_due()
    elif cmd == "crashed" and len(rest) == 1: crashed(rest[0])
    elif cmd == "edit": edit()
    elif cmd == "clean": clean()
    elif cmd == "update-check": update_check()
    elif cmd == "context" and len(rest) == 2: set_context(*rest)
    elif cmd == "connect" and len(rest) <= 1: connect(*rest)
    elif cmd == "add-model" and not rest: become("install", "--setup", "--no-start")
    elif cmd == "monitor": become("monitor", *rest)
    else: print(__doc__.strip()); sys.exit(0 if cmd in ("help", "-h", "--help") else 2)
