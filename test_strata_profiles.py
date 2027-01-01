# python3 test_strata_profiles.py: the patch rules on a fresh setup-style config
import hashlib
import importlib.util
import re
import subprocess
import sys

sys.dont_write_bytecode = True   # no __pycache__ in the plugin folder

spec = importlib.util.spec_from_file_location("sp", __file__.replace("test_strata_profiles.py", "strata-profiles.py"))
sp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sp)

cfg = {"args": ["--native", "m.gguf", "--max-context", "65536", "--vision", "--kv", "int8"],
       "args_written": ["--max-context", "65536"], "env": {"A": "1", "DROP": "x"}, "sampling": {"t": 1}}
patches = {"*": {"args": {"--max-context": "262144"}},
           "orn-*, other": {"args": {"--kv": "q8_0", "--mtp": "1", "--vision": None, "--fast": True},
                            "env": {"B": 2, "DROP": None}, "set": {"sampling": None, "vision": {"gpu": False}}}}
for p in sp.matching(patches, "orn-1"):
    sp.patch_config(cfg, p)

assert cfg["args"] == ["--native", "m.gguf", "--max-context", "262144", "--kv", "q8_0", "--mtp", "1", "--fast"], cfg["args"]
assert cfg["args_written"] == ["--max-context", "262144", "--kv", "q8_0", "--mtp", "1", "--fast"]
assert cfg["env"] == {"A": "1", "B": "2"}
assert "sampling" not in cfg and cfg["vision"] == {"gpu": False}
assert len(sp.matching(patches, "coder")) == 1 and len(sp.matching(patches, "other")) == 2
# a flag in Strata's user_args (applied over args at every start) is patched there too; others stay out of it
cfg = {"args": ["--vram-reserve-mib", "3072"], "user_args": ["--adapt-every", "1", "--vram-reserve-mib", "3072"]}
sp.patch_config(cfg, {"args": {"--vram-reserve-mib": "2700", "--kv": "q8_0"}})
assert cfg["user_args"] == ["--adapt-every", "1", "--vram-reserve-mib", "2700"], cfg["user_args"]
assert cfg["args"] == ["--vram-reserve-mib", "2700", "--kv", "q8_0"]

# our profiles: prefixed and valid for `strata profile`; a same-named profile pointing elsewhere is not ours
assert sp.profile_name("swift-iq3_s") == "omarchy-swift-iq3_s"
assert sp.profile_name("Swift.IQ3.UD") == "omarchy-swift-iq3-ud"
out = sp.CONFIGS / "x.json"
assert sp.ours("omarchy-y", str(sp.CONFIGS / "y.json")) and sp.ours("omarchy-swift-iq3-ud", str(sp.CONFIGS / "Swift.IQ3.UD.json"))
assert not sp.ours("omarchy-x", "/home/u/Strata/strata-x.json")              # points elsewhere
assert not sp.ours("omarchy-x", str(sp.CONFIGS / "y.json"))                  # our folder, another model's copy
assert not sp.ours("my-y", str(sp.CONFIGS / "y.json"))                       # the person's profile on our copy
assert not sp.ours("omarchy-y", None) and not sp.ours("omarchy-y", str(sp.CONFIGS / "y.txt"))
# 0.3.7 copies carry their content's hash: configs/<id>-<12 hex>.json, for that id only
h = sp.config_path("y", "{}\n")
assert h.parent == sp.CONFIGS and re.fullmatch(r"y-[0-9a-f]{12}\.json", h.name) and sp.ours("omarchy-y", str(h))
assert sp.config_path("y", "{}\n") == h and sp.config_path("y", "{ }\n") != h
assert not sp.ours("omarchy-x", str(h)) and not sp.ours("omarchy-y", str(sp.CONFIGS / "y-nothex12345.json"))

# the patched copies can hold an api_key: owner-only, also when they replace an older world-readable file
import contextlib, io, json, os, re, tempfile
from pathlib import Path
os.umask(0o022)
with tempfile.TemporaryDirectory() as d:
    folder = Path(d) / "configs"
    folder.mkdir(mode=0o755)
    sp.private_dir(folder)
    assert folder.stat().st_mode & 0o777 == 0o700
    f = folder / "m.json"
    f.write_text("old")
    f.chmod(0o644)
    sp.write_private(f, '{"api_key": "k"}')
    assert f.stat().st_mode & 0o777 == 0o600 and f.read_text() == '{"api_key": "k"}'
    assert [p.name for p in folder.iterdir()] == ["m.json"]

# image generation runs only on Strata code that hands the prompt to sd-cli in a file, not on its command line
with tempfile.TemporaryDirectory() as d:
    serve = Path(d) / "serve"
    serve.mkdir()
    assert not sp.image_prompts_private(d)                               # no serve/images.py
    assert not sp.image_prompts_private(None)                            # serving copy not found
    (serve / "images.py").write_text('cmd = ["sd-cli", "-p", job["prompt"]]')
    assert not sp.image_prompts_private(d)
    (serve / "images.py").write_text('cmd = ["sd-cli", "--prompt-file", prompt_file]')
    assert sp.image_prompts_private(d)
# launched(): only the host and server of this launch count (their environment carries its marker); it follows that
# host for as long as it runs, also after `strata runtime start` gave up waiting (review of 7831441)
import subprocess as _sp
def marked(m):
    k = _sp.Popen([sys.executable, "-c", "print(1, flush=True); import time; time.sleep(30)"],
                  env={**os.environ, sp.LAUNCH_ENV: m}, stdout=_sp.PIPE)
    k.stdout.readline()                                                  # running its own program (environ is its own)
    return k
class P:                                                                 # `strata runtime start`
    def __init__(self, rc=None, after=0): self.rc, self.killed, self.after = rc, False, after
    def poll(self):
        self.after -= 1
        return self.rc if self.after < 0 else None                            # running for `after` more polls
    def wait(self): return self.rc
    def kill(self): self.killed, self.rc = True, -9
host, kid, other = marked("m1"), marked("m1"), marked("m2")
real_json, real_sleep = sp.strata_json, sp.time.sleep
try:
    assert sp.launched_by(kid.pid, "m1") and not sp.launched_by(kid.pid, "m2") and not sp.launched_by(os.getpid(), "m1")
    assert not sp.launched_by(None, "m1")
    def seq(*answers):
        it = iter(answers)
        sp.strata_json = lambda *a: next(it)
    sp.time.sleep = lambda s: None
    starting = {"state": "starting", "owner_id": "o1", "host_pid": host.pid, "child_pid": None}
    serving = {**starting, "child_pid": kid.pid}
    # a slow start: p's own wait ran out (rc 8) while our host goes on; the server is still found and checked
    seq(starting, starting, starting, serving)
    st, proc = sp.launched("p", P(8), "m1")
    assert proc == (kid.pid, os.getcwd()) and st["owner_id"] == "o1", (st, proc)
    # a server of the same name from another launch (no marker, or another one) is never taken
    seq(starting, {**starting, "child_pid": other.pid}, {"state": "stopped"})
    assert sp.launched("p", P(0), "m1") == ({}, None)                           # p and its host ended: nothing serves
    # one start, two owners (Strata's fallback to the previous engine, #5400): the first was checked (done), it failed,
    # the same start runs the profile again under a new owner: that one's server is returned to be checked too
    kid2 = marked("m1")
    try:
        failed = {**serving, "state": "failed"}
        second = {"state": "starting", "owner_id": "o2", "host_pid": host.pid, "child_pid": kid2.pid}
        seq(failed, failed, {"state": "stopped"}, {**second, "child_pid": None}, second)
        st, proc = sp.launched("p", P(), "m1", done={"o1"})
        assert st["owner_id"] == "o2" and proc == (kid2.pid, os.getcwd()), (st, proc)
        # p still runs while the checked owner is gone: keep waiting, not "nothing serves"
        seq({"state": "stopped"}, {"state": "stopped"}, second)
        assert sp.launched("p", P(), "m1", done={"o1"})[1] == (kid2.pid, os.getcwd())
        # p ended while the checked owner still answers: nothing new of this launch
        seq(failed)
        assert sp.launched("p", P(6), "m1", done={"o1"}) == ({}, None)
    finally:
        kid2.kill()
        kid2.wait()
    seq({**starting, "host_pid": other.pid, "owner_id": "o2"}, {"state": "stopped"})
    assert sp.launched("p", P(1), "m1") == ({}, None)                           # p ended before a host of its own
    # p ends right after its host's state is written: a status read before that must not count as "no host"
    seq({"state": "stopped"}, starting, serving)
    assert sp.launched("p", P(8, after=1), "m1")[1] == (kid.pid, os.getcwd())
    # no answer from Strata is not "our host ended": keep following
    seq(starting, {}, {}, serving)
    assert sp.launched("p", P(), "m1")[1] == (kid.pid, os.getcwd())
    # past the limit the launch ends: p is killed and that exact owner is returned to be stopped
    p = P()
    seq(starting, starting, starting)
    assert sp.launched("p", p, "m1", limit=-1) == ({"owner_id": "o1"}, None) and p.killed
    seq(*[{"state": "stopped"}] * 3, starting)                                    # killed while its host started
    assert sp.launched("p", P(), "m1", limit=-1) == ({"owner_id": "o1"}, None)
finally:
    sp.strata_json, sp.time.sleep = real_json, real_sleep
    for k in (host, kid, other):
        k.kill()
        k.wait()

# /?q= links: the page may fill in the question, not send it (Niko1221/Strata#4221); unreadable counts as sending
with tempfile.TemporaryDirectory() as d:
    web = Path(d) / "serve" / "web"
    web.mkdir(parents=True)
    assert sp.web_sends_links(d)                                         # no page to check
    (web / "app.js").write_text('const startQuestion = new URLSearchParams(location.search).get("q");\n'
                                'loadHealth().then(() => { if (startQuestion) { $("input").value = startQuestion; send(); } });\n'
                                '$("send").onclick = () => send();\n')
    assert sp.web_sends_links(d)
    (web / "app.js").write_text('const startQuestion = new URLSearchParams(location.search).get("q");\n'
                                'loadHealth().then(() => { if (startQuestion) { $("input").value = startQuestion; $("input").focus(); } });\n'
                                '$("send").onclick = () => send();\n')
    assert not sp.web_sends_links(d)
    (web / "app.js").write_text('$("send").onclick = () => send();\n')    # no ?q= shortcut at all
    assert not sp.web_sends_links(d)

# Pillow in the server's Python: 13+ or none; anything else (or unknown) refuses a model with the picture reader on
assert sp.pillow_safe("13.0.0") and sp.pillow_safe("14.1") and sp.pillow_safe("none")
assert not sp.pillow_safe("12.3.0") and not sp.pillow_safe(None) and not sp.pillow_safe("")
exe, env = sp.proc_python(os.getpid())                                 # this very process's Python
version = sp.pillow_version(exe, env, os.getcwd())
assert exe and version and (version == "none" or version[0].isdigit()), (exe, version)
assert sp.proc_python(2**22 + 12345) is None                           # no such process
assert sp.pillow_version("/nonexistent/python", {}, "/") is None

with tempfile.TemporaryDirectory() as d:
    (Path(d) / "serve" / "web").mkdir(parents=True)
    (Path(d) / "serve" / "web" / "app.js").write_text("// no ?q= shortcut\n")
    real_pillow = sp.pillow_version
    sp.pillow_version = lambda exe, env, root: "12.3.0"
    assert sp.refusals({"args": []}, ("/py", {}), d) == []                # picture reader off: Pillow does not matter
    assert len(sp.refusals({"vision": {"mmproj": "m"}}, ("/py", {}), d)) == 1
    assert len(sp.refusals({"vision": {"mmproj": "m"}}, None, d)) == 1    # Python unknown: refused
    sp.pillow_version = lambda exe, env, root: "13.0.0"
    assert sp.refusals({"vision": {"mmproj": "m"}}, ("/py", {}), d) == []
    assert len(sp.refusals({"images": {"exe": "sd-cli"}}, ("/py", {}), d)) == 1   # no serve/images.py here
    sp.pillow_version = real_pillow

# launch_python: the Python, environment and folder a launcher like Strata's (`exec "$PY" "$APP/strata.py"`) runs
with tempfile.TemporaryDirectory() as d:
    app = Path(d) / "app"
    (app / "bin").mkdir(parents=True)
    (app / "strata.py").write_text("import time; time.sleep(5)\n")
    (app / "bin" / "strata").write_text(f'#!/bin/sh\nAPP={app}\nPY={sys.executable}\nMARK=1; export MARK\n'
                                        'exec "$PY" "$APP/strata.py" "$@"\n')
    (app / "bin" / "strata").chmod(0o755)
    real_cli = sp.STRATA
    sp.STRATA = [str(app / "bin" / "strata")]
    exe, env, root = sp.launch_python()
    assert exe == sys.executable and env.get("MARK") == "1" and root == os.path.realpath(app), (exe, root)
    sp.STRATA = [str(app / "bin" / "missing")]
    assert sp.launch_python() is None                                   # no such command
    sp.STRATA = ["true"]
    assert sp.launch_python() is None                                   # never runs strata.py
    sp.STRATA = real_cli

# start_plan: the start is pinned to what Strata's own plan names (revision, digest) and the checks read exactly those
# bytes; no plan, a config that is not this tool's copy, or bytes changed since the plan is a refusal (review of 7c32d67)
with tempfile.TemporaryDirectory() as d:
    real = (sp.CONFIGS, sp.bridge)
    sp.CONFIGS = Path(d)
    body = json.dumps({"vision": {"mmproj": "x"}}).encode()
    copy = Path(d) / f"m-{hashlib.sha256(body).hexdigest()[:12]}.json"
    copy.write_bytes(body)
    digest = hashlib.sha256(body).hexdigest()
    def plan(src, dg, rev="r" * 16):
        sp.bridge = lambda will, action, name, params: (
            {"ok": True, "plan": {"launch": {"profile_revision": rev, "source_config": str(src)}, "source_sha256": dg}}
            if action == "runtime.start.plan" and name == "omarchy-m" else {})
    try:
        plan(copy, digest)
        assert sp.start_plan("omarchy-m", ("py", {}, "/s")) == ("r" * 16, digest, {"vision": {"mmproj": "x"}})
        for src, dg, rev, why in ((copy, None, "r" * 16, "no start plan"), (copy, digest, None, "no start plan"),
                                  (Path(d) / "other.json", digest, "r" * 16, "not this tool's copy"),
                                  (copy, "0" * 64, "r" * 16, "changed while it was checked")):
            plan(src, dg, rev)
            try:
                sp.start_plan("omarchy-m", ("py", {}, "/s"))
                raise AssertionError(f"planned: {why}")
            except ValueError as e:
                assert why in str(e), e
        sp.bridge = lambda *a: {}                                              # no answer
        try:
            sp.start_plan("omarchy-m", ("py", {}, "/s"))
            raise AssertionError("planned without an answer")
        except ValueError:
            pass
    finally:
        sp.CONFIGS, sp.bridge = real

# start: a model that would be refused is never started, and what runs is not stopped
with tempfile.TemporaryDirectory() as d:
    saved = {k: getattr(sp, k) for k in ("CONFIGS", "models", "apply", "launch_python", "pillow_version", "stop", "profiles")}
    calls = []
    sp.CONFIGS = Path(d)
    (Path(d) / "m.json").write_text(json.dumps({"vision": {"mmproj": "x"}}))
    (Path(d) / "serve" / "web").mkdir(parents=True)
    (Path(d) / "serve" / "web" / "app.js").write_text("// fills in only\n")
    sp.models = lambda: [{"id": "m"}]
    sp.profiles = lambda: {"omarchy-m": {"source_config": str(Path(d) / "m.json"), "revision": "r"}}
    sp.apply = lambda ids: ids
    sp.launch_python = lambda: ("/py", {}, d)
    sp.pillow_version = lambda exe, env, root: "12.3.0"
    sp.start_plan = lambda name, will: ("0" * 16, "0" * 64, json.loads((Path(d) / "m.json").read_text()))
    sp.stop = lambda: calls.append("stop")
    real_popen, subprocess.Popen = subprocess.Popen, lambda *a, **k: calls.append("popen")
    try:
        try:
            sp.start("m")
            raise AssertionError("started")
        except SystemExit as e:
            assert "not started" in str(e) and "Pillow 12.3.0" in str(e), e
        assert calls == [], calls                                           # nothing stopped, nothing launched
        sp.launch_python = lambda: None
        try:
            sp.start("m")
        except SystemExit as e:
            assert "could not tell which Python" in str(e), e
        assert calls == [], calls
    finally:
        subprocess.Popen = real_popen
        for k, v in saved.items():
            setattr(sp, k, v)

# the server is frozen while it is checked: its whole group (own session, as `strata runtime` starts it)
import signal
import subprocess
import time
srv = subprocess.Popen([sys.executable, "-c", "import socket, subprocess, sys, time\n"
                        "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
                        "s = socket.socket(); s.bind(('127.0.0.1', 0)); s.listen(); print(c.pid, flush=True); time.sleep(60)"],
                       start_new_session=True, stdout=subprocess.PIPE, text=True)
child = int(srv.stdout.readline())
state = lambda pid: Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
assert sp.listening(srv.pid) and not sp.listening(os.getpid())
sp.signal_server(srv.pid, signal.SIGSTOP)
for _ in range(50):
    if state(srv.pid) == state(child) == "T":
        break
    time.sleep(0.02)
assert state(srv.pid) == state(child) == "T", (state(srv.pid), state(child))   # the engine stops with the server
sp.signal_server(srv.pid, signal.SIGCONT)
sp.signal_server(srv.pid, signal.SIGKILL)
assert srv.wait(5) == -signal.SIGKILL
sp.signal_server(srv.pid, signal.SIGKILL)                                # gone already: no error

# the strata command: a checkout folder (0.2.16 terminal/ layout or older), and an old command after the layout move
import tempfile
from pathlib import Path
with tempfile.TemporaryDirectory() as d:
    new, old = Path(d) / "new", Path(d) / "old"
    for base in (new / "terminal", old):
        (base / "bin").mkdir(parents=True); (base / "bin" / "strata").write_text("")
        (base / ".venv" / "bin").mkdir(parents=True); (base / ".venv" / "bin" / "python").write_text("")
    t = new / "terminal"
    assert sp.resolve_cli(str(new)) == ["env", f"STRATA_PYTHON={t}/.venv/bin/python", f"{t}/bin/strata"]
    assert sp.resolve_cli(str(old)) == ["env", f"STRATA_PYTHON={old}/.venv/bin/python", f"{old}/bin/strata"]
    # a pre-0.2.16 command on a checkout that moved: followed into terminal/; one that still exists is untouched
    assert sp.resolve_cli(f"env STRATA_PYTHON={new}/.venv/bin/python {new}/bin/strata") == \
        ["env", f"STRATA_PYTHON={t}/.venv/bin/python", f"{t}/bin/strata"]
    assert sp.resolve_cli(f"env STRATA_PYTHON={old}/.venv/bin/python {old}/bin/strata") == \
        ["env", f"STRATA_PYTHON={old}/.venv/bin/python", f"{old}/bin/strata"]
assert sp.resolve_cli(None) == ["strata"] and sp.resolve_cli("strata") == ["strata"]

# patches.json mistakes are named instead of doing nothing (or crashing in patch_config)
assert sp.patch_problems(patches) == [] and sp.patch_problems({}) == []
assert sp.patch_problems({"*": {"profile": {"port": 8095}, "env": {"A": None, "B": 1}, "set": {"vision": None}}}) == []
bad = sp.patch_problems({"*": {"arg": {}}, "a": {"args": ["--x"]}, "b": {"args": {"max-context": "1", "--y": [1]}},
                         "c": {"profile": {"prot": 1}}, "d": {"env": {"E": True}}, "e": [], "f": {"set": 3}})
assert len(bad) == 8, bad
assert sp.patch_problems([]) and 'unknown' in bad[0] and '"prot"' in bad[4], bad

# variants: an entry with "base" is a model of its own on the base's config; the globs patch it like any id
with tempfile.TemporaryDirectory() as d:
    real, sp.PATCHES = sp.PATCHES, Path(d) / "patches.json"
    try:
        v = {"*": {"args": {"--max-context": "262144"}}, "orn-*": {"args": {"--expert-vram": "6.3"}},
             "orn-1-128k": {"base": "orn-1", "args": {"--max-context": "131072", "--expert-vram": "7.8"}},
             "orn-gone": {"base": "nope"}, "Taken.1": {"base": "orn-1"}}
        found = [{"id": "orn-1", "name": "Orn", "source_config": "/c/orn-1.json"}, {"id": "taken-1", "name": "T"}]
        assert sp.patch_problems(v) == [] and sp.with_variants(found) == found            # no file yet
        sp.PATCHES.write_text(json.dumps(v))
        got = sp.with_variants(found)
        # neither an unknown base nor an id whose profile name an installed model has adds anything
        assert [m["id"] for m in got] == ["orn-1", "taken-1", "orn-1-128k"]
        assert got[2] == {**found[0], "id": "orn-1-128k", "base": "orn-1"}
        cfg = {"args": ["--native", "m.gguf", "--max-context", "65536"]}
        for p in sp.matching(v, "orn-1-128k"):
            sp.patch_config(cfg, p)
        assert cfg["args"] == ["--native", "m.gguf", "--max-context", "131072", "--expert-vram", "7.8"], cfg["args"]
        # the key becomes a file name and a profile name: no pattern, no path, no name its base or a variant has
        for key in ("orn-*", "a, b", "../../x", "/abs", ".x", "a/b", "", "a\n", "orn.1", "orn-1"):
            assert len(sp.patch_problems({key: {"base": "orn-1"}})) == 1, key
        assert len(sp.patch_problems({"o-a.b": {"base": "orn-1"}, "o-a-b": {"base": "orn-1"}})) == 1
        long = "m" * 60
        assert len(sp.patch_problems({long + "-64k": {"base": long}})) == 1                # cut to the same 64 characters
        # its size is its base's: Strata is asked about the base, never about an id it does not know
        asked, real_strata = [], (sp.strata_json, sp.strata)
        weights = Path(d) / "m.gguf"
        os.truncate(os.open(weights, os.O_CREAT | os.O_WRONLY), 110 * 2**20)      # sparse
        def fake(*a):
            if a[:2] == ("models", "inspect"):
                asked.append(a[2])
                return {"components": {"components": [{"name": "native", "path": str(weights)}]}}
            return {"models": found[:1]} if a[:2] == ("models", "list") else {}
        sp.strata_json, sp.strata = fake, lambda *a, **k: subprocess.CompletedProcess(a, 0, "strata 1", "")
        try:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                sp.details()
            sizes = json.loads(out.getvalue())["models"]
            assert sizes["orn-1-128k"]["disk_gb"] == sizes["orn-1"]["disk_gb"] == 0.1 and set(asked) == {"orn-1"}, sizes
        finally:
            sp.strata_json, sp.strata = real_strata
        # a file with a mistake, of any shape, never breaks the model list
        for body in ("{broken", "[]", "3", '{"x": []}', '{"x": {"base": []}}', '{"x": {"base": {}}}', '{"x": {"base": 3}}'):
            sp.PATCHES.write_text(body)
            assert sp.with_variants(found) == found, body
        # starting a variant such a mistake hides names the mistake, not an unknown model
        real_models, sp.models = sp.models, lambda: found
        try:
            sp.start("orn-1-128k")
            raise AssertionError("started")
        except SystemExit as e:
            assert "nothing applied" in str(e), e
        finally:
            sp.models = real_models
    finally:
        sp.PATCHES = real

# idle: the latest of boot, request events and finished requests; never while a request runs or with nothing known
snap = {"instance": {"boot_time": 1000}, "work": {"active": 0, "queued": 0},
        "activity": {"events": [{"at": 1500}, {"at": 1600}]}, "recent": [{"time": 1650, "duration_s": 50}]}
assert sp.idle_seconds(snap, 2000) == 300
assert sp.idle_seconds({"instance": {"boot_time": 1000}}, 1600) == 600            # booted, never asked
assert sp.idle_seconds({**snap, "work": {"active": 1}}, 9999) is None
assert sp.idle_seconds({**snap, "work": {"queued": 2}}, 9999) is None
assert sp.idle_seconds({}, 9999) is None

# the model list's mark: every name the matching patches set, once, the most specific entry (last in the file) first
assert sp.yours(patches, "orn-1") == ["--kv", "--mtp", "--vision", "--fast", "B", "DROP", "sampling", "vision", "--max-context"]
assert sp.yours(patches, "coder") == ["--max-context"] and sp.yours({}, "x") == []

# the context and headroom shown are those the model starts with: our patched copy over the installed config, and in
# either Strata's user_args over args; without a readable config, what `strata models list` reports
with tempfile.TemporaryDirectory() as d:
    inst, copy = Path(d) / "strata-ink.json", Path(d) / "ink-0123456789ab.json"
    inst.write_text(json.dumps({"args": ["--max-context", "32768"]}))
    copy.write_text(json.dumps({"args": ["--native", "m", "--max-context", "81920", "--vram-reserve-mib", "1024"]}))
    m = {"id": "ink", "context_tokens": 4096, "source_config": str(inst)}
    assert sp.live_context(m, copy) == 81920 and sp.live_context(m) == 32768
    assert sp.usable_vram(m, 16.0, 1.0, copy) == 15.0 and sp.usable_vram(m, 16.0, 1.0) == 16.0
    copy.write_text(json.dumps({"args": ["--max-context", "81920", "--vram-reserve-mib", "1024"],
                                "user_args": ["--max-context", "65536", "--vram-reserve-mib", "2048"]}))
    assert sp.live_context(m, copy) == 65536 and sp.usable_vram(m, 16.0, 1.0, copy) == 14.0
    for body in ('{"args": ["--max-context"]}', '{"args": ["--max-context", "x"]}', "{broken", "[]", "3", '{"args": 5}'):
        copy.write_text(body)
        assert sp.live_context(m, copy) == 4096 and sp.usable_vram(m, 16.0, 1.0, copy) == 16.0, body
    assert sp.live_context({"id": "gone", "context_tokens": 4096, "source_config": "/nonexistent"}) == 4096

# idle_stop: stops the ready model past the limit; never a busy one, one under the limit, or another server's snapshot
def run_idle(minutes, snap, inst="i1"):
    stopped, real = [], (sp.models, sp.status, sp.strata_json, sp.strata, sp.time.time)
    sp.models = lambda: [{"id": "a"}, {"id": "b"}]
    sp.status = lambda mid, profs, poll=False: {"state": "ready", "owner_id": "o1", "instance_id": inst} if mid == "b" else {}
    sp.strata_json = lambda *a: {"snapshot": snap}
    sp.strata = lambda *a, **k: stopped.append(a) or subprocess.CompletedProcess(a, 0, "", "")
    sp.time.time = lambda: 10_000
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            sp.idle_stop(minutes)
    finally:
        sp.models, sp.status, sp.strata_json, sp.strata, sp.time.time = real
    return stopped
quiet = {"instance": {"id": "i1", "boot_time": 10_000 - 31 * 60}, "work": {}}
assert run_idle(30, quiet) == [("runtime", "stop", "--profile", "omarchy-b", "--wait", "60",
                                "--if-owner-id", "o1", "--if-instance-id", "i1")]          # only the server checked
assert run_idle(45, quiet) == []                                                   # not idle long enough
assert run_idle(30, {**quiet, "work": {"active": 1}}) == []                        # a request runs
assert run_idle(30, quiet, inst="other") == []                                     # the snapshot is another server's
# Strata decides: profiles come from `strata profile list` (its own folder, wherever STRATA_PROFILE_DIR puts it),
# runtime state from `strata runtime status`; the files in sp.PROFILES are only removed by clean, never trusted
class FakeStrata:
    """profs: {name: config}, each at revision "r-<name>"; running: names on that revision, or {name: other revision}
    for a server of the same name started from a profile elsewhere (the runtime folder is shared)."""
    def __init__(self, profs, running, ok=True, started=None):
        self.profs, self.ok, self.stopped = profs, ok, []
        self.running = running if isinstance(running, dict) else {n: f"r-{n}" for n in running}
        # what this tool started (STARTED): by default the servers on our own profile's revision
        self.started = {n for n, r in self.running.items() if r == f"r-{n}"} if started is None else set(started)
    def json(self, *a):
        if a[:2] == ("profile", "list"):
            return {"ok": True, "profiles": [{"id": n, "source_config": c, "revision": f"r-{n}"}
                                             for n, c in self.profs.items()]} if self.ok else {}
        if a[:2] == ("profile", "show"):
            return {"ok": True, "profile": {"id": a[2], "source_config": self.profs[a[2]], "overrides": {}}}
        if a[:2] == ("runtime", "status"):
            n = a[3]
            if self.running.get(n) == "?":
                return {}                                                     # no answer
            return {"state": "ready", "instance_id": f"i-{n}-{self.running[n]}", "owner_id": f"o-{n}",
                    "profile_revision": self.running[n]} \
                if n in self.running else {"state": "stopped"}
        return {}
    def run(self, *a, **k):
        self.calls = getattr(self, "calls", []) + [a]
        if a[:2] == ("profile", "create") or a[:2] == ("profile", "use-config"):
            self.profs[a[2]] = a[4]
        if a[:2] == ("runtime", "stop"):
            n = a[3]
            want = dict(zip(a[6::2], a[7::2]))                                # --if-owner-id / --if-instance-id
            now = self.json("runtime", "status", "--profile", n)
            if any(now.get(k) != want[f] for k, f in (("owner_id", "--if-owner-id"), ("instance_id", "--if-instance-id"))
                   if f in want):
                return subprocess.CompletedProcess(a, 6, '{"error": "instance_changed_after_stop_plan"}', "")
            self.stopped.append(n)
            self.running.pop(n, None)
        return subprocess.CompletedProcess(a, 0, "", "")
    def __enter__(self):
        if self.started:
            sp.STARTED.write_text(json.dumps({n: f"i-{n}-{self.running[n]}" for n in self.started}))
        self.real = (sp.strata_json, sp.strata, sp.models)
        sp.strata_json, sp.strata = self.json, self.run
        sp.models = lambda: [{"id": n.removeprefix("omarchy-"), "source_config": "/s/x.json"} for n in self.profs if n.startswith("omarchy-")]
        return self
    def __exit__(self, *e):
        sp.strata_json, sp.strata, sp.models = self.real

with tempfile.TemporaryDirectory() as d:
    real, real_started = (sp.PROFILES, sp.RUNTIME, sp.CONFIGS, sp.PATCHES), sp.STARTED
    sp.STARTED = Path(d) / "started.json"
    sp.PROFILES, sp.RUNTIME, sp.CONFIGS, sp.PATCHES = Path(d) / "p", Path(d) / "r", Path(d) / "c", Path(d) / "patches.json"
    for f in (sp.PROFILES, sp.RUNTIME, sp.CONFIGS):
        f.mkdir()
    C = lambda n: str(sp.CONFIGS / f"{n}.json")
    try:
        # the files in our default folder say "ours", but Strata uses another folder where omarchy-a is the person's:
        # Strata's list wins, so a stop by name never reaches it (review of 8d2e16a, first point)
        (sp.PROFILES / "omarchy-a.json").write_text(json.dumps({"source_config": C("a")}))
        with FakeStrata({"omarchy-a": "/home/u/mine/a.json", "omarchy-b": C("b")}, {"omarchy-a", "omarchy-b"}) as f:
            assert sp.status("a", sp.profiles()) == {} and sp.status("b", sp.profiles())["state"] == "ready"
            with contextlib.redirect_stdout(io.StringIO()):
                sp.stop()
            assert f.stopped == ["omarchy-b"], f.stopped
        # a runtime record in the wrong place only makes polling show "stopped"; stop always asks Strata
        with FakeStrata({"omarchy-b": C("b")}, {"omarchy-b"}) as f:
            assert sp.status("b", sp.profiles(), poll=True) == {}
            (sp.RUNTIME / "omarchy-b.json").write_text("{}")
            assert sp.status("b", sp.profiles(), poll=True)["state"] == "ready"
        # an identical profile elsewhere has the same revision (Strata hashes the content only): a server on our own
        # revision that this tool did not start is not ours either; not shown, not stopped (review of eba50dd)
        sp.STARTED = Path(d) / "started.json"
        sp.STARTED.write_text("{}")
        with FakeStrata({"omarchy-b": C("b")}, {"omarchy-b"}, started=[]) as f:
            assert f.running["omarchy-b"] == "r-omarchy-b" and sp.status("b", sp.profiles()) == {}
            with contextlib.redirect_stdout(io.StringIO()) as out:
                sp.stop()
            assert f.stopped == [] and "this tool did not start" in out.getvalue()
        # a server of our profile's name started from a profile elsewhere runs on another revision: not ours, so it is
        # neither shown nor stopped, and start refuses instead of freezing it; one this tool started stays ours after
        # Apply moved the profile to a new revision
        sp.STARTED = Path(d) / "started.json"
        with FakeStrata({"omarchy-b": C("b")}, {"omarchy-b": "r-elsewhere"}) as f:
            assert sp.status("b", sp.profiles()) == {}
            with contextlib.redirect_stdout(io.StringIO()):
                sp.stop()
            assert f.stopped == [] and not sp.mine("omarchy-b", {"state": "ready"})
            sp.STARTED.write_text(json.dumps({"omarchy-b": "i-omarchy-b-r-elsewhere"}))
            assert sp.status("b", sp.profiles())["state"] == "ready"
            sp.STARTED.unlink()
            real_apply, sp.apply = sp.apply, lambda ids=None: set(ids)
            real_checks = sp.launch_python, sp.refusals
            sp.launch_python, sp.refusals = lambda: ("py", {}, "/s"), lambda *a: []         # the safety checks pass
            real_plan, sp.start_plan = sp.start_plan, lambda name, will: ("0" * 16, "0" * 64, {})
            Path(C("b")).write_text("{}")
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    sp.start("b")
                raise AssertionError("started over a server not ours")
            except SystemExit as e:
                assert "left alone" in str(e), e
            # a stale record (host killed by a session restart) is no server: start goes on to Strata's start, which
            # clears it only once the old server is gone
            real_json, real_bridge = f.json, sp.bridge
            sp.strata_json = lambda *a: {"state": "stale", "error": "owner_host_lost"} if a[:2] == ("runtime", "status") \
                else real_json(*a)
            sp.bridge = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("bridge"))
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    sp.start("b")
                raise AssertionError("not started")
            except RuntimeError as e:
                assert str(e) == "bridge", e
            finally:
                sp.strata_json, sp.bridge = real_json, real_bridge
                sp.apply = real_apply
                sp.launch_python, sp.refusals = real_checks
                sp.start_plan = real_plan
            assert f.stopped == []

        # no answer from Strata: nothing is ours, nothing stopped, nothing removed
        with FakeStrata({"omarchy-b": C("b")}, {"omarchy-b"}, ok=False) as f:
            assert sp.status("b", sp.profiles()) == {}
            for fn in (sp.stop, sp.clean):
                try:
                    fn()
                    raise AssertionError(fn)
                except SystemExit:
                    pass
            assert f.stopped == []

        # clean: our profiles stopped and removed with their logs and copies; a profile of the person's stays, even one
        # named like ours or pointing into our folder, and so does a copy one of them uses (review, second point)
        for n in ("a", "b", "c", "shared"):
            Path(C(n)).write_text("{}")
        sp.PATCHES.write_text("{}")
        profs = {"omarchy-a": C("a"), "omarchy-b": C("b"), "omarchy-c": "/home/u/mine/c.json", "omarchy-x": C("c"),
                 "my-shared": C("shared"), "launch-q": "/s/launch.json"}
        for n, c in profs.items():
            (sp.PROFILES / f"{n}.json").write_text(json.dumps({"source_config": c}))
        (sp.PROFILES / "omarchy-b.json").write_text("not json")      # Strata's file is elsewhere: ours, not removable here
        profs["omarchy-d"] = C("d")
        Path(C("d")).write_text("{}")
        (sp.PROFILES / "omarchy-d.json").write_text(json.dumps({"source_config": C("d")}))
        for f in ("omarchy-a.server.log", "omarchy-a.host.log", "omarchy-c.server.log", "omarchy-d.server.log"):
            (sp.RUNTIME / f).write_text("")
        sp.STARTED.write_text("{}")
        with FakeStrata(profs, {"omarchy-a": "r-omarchy-a", "omarchy-c": "r-omarchy-c", "omarchy-d": "r-elsewhere"}) as f:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                sp.clean()
            assert f.stopped == ["omarchy-a"], f.stopped
        assert sorted(p.name for p in sp.PROFILES.iterdir()) == ["launch-q.json", "my-shared.json", "omarchy-b.json",
                                                                "omarchy-c.json", "omarchy-d.json", "omarchy-x.json"]
        assert sorted(p.name for p in sp.RUNTIME.iterdir()) == ["omarchy-b.json", "omarchy-c.server.log", "omarchy-d.server.log"]
        # every copy stays (a profile in a folder Strata does not list may use one), and so does the started record
        # while a server of ours may still be out there (omarchy-d's name runs elsewhere)
        assert sorted(p.name for p in sp.CONFIGS.iterdir()) == ["a.json", "b.json", "c.json", "d.json", "shared.json"]
        assert sp.PATCHES.exists() and sp.STARTED.exists() and "rm -r" in out.getvalue()
        assert "omarchy-b: stopped, but its file is not in" in out.getvalue()
    finally:
        sp.PROFILES, sp.RUNTIME, sp.CONFIGS, sp.PATCHES = real
        sp.STARTED = real_started
# a server replaced between the check and the stop is not the one checked: the stop names the checked owner and instance,
# so Strata refuses it; stop, idle stop and clean leave it, its logs and its profile (review of 7831441)
class Replaced(FakeStrata):
    """Each runtime status answer is the first one this tool read; the server running by the time it stops is new."""
    def json(self, *a):
        st = super().json(*a)
        if a[:2] == ("runtime", "status") and st.get("instance_id") and not getattr(self, "swapped", False):
            self.swapped = True
            self.running[a[3]] = "r-new"                                      # a new instance after this answer
            return st
        return st
with tempfile.TemporaryDirectory() as d:
    real, real_started = (sp.PROFILES, sp.RUNTIME, sp.CONFIGS), sp.STARTED
    sp.PROFILES, sp.RUNTIME, sp.CONFIGS, sp.STARTED = Path(d) / "p", Path(d) / "r", Path(d) / "c", Path(d) / "s.json"
    for f in (sp.PROFILES, sp.RUNTIME, sp.CONFIGS):
        f.mkdir()
    try:
        c = str(sp.CONFIGS / "u.json")
        Path(c).write_text("{}")
        (sp.PROFILES / "omarchy-u.json").write_text(json.dumps({"source_config": c}))
        (sp.RUNTIME / "omarchy-u.server.log").write_text("")
        for run in (sp.stop, sp.clean):
            with Replaced({"omarchy-u": c}, {"omarchy-u"}) as f:
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    run()
                assert f.stopped == [] and f.running == {"omarchy-u": "r-new"}, (run, f.stopped)
                assert "not the server that was checked" in out.getvalue(), out.getvalue()
            assert (sp.PROFILES / "omarchy-u.json").exists() and (sp.RUNTIME / "omarchy-u.server.log").exists()
        with FakeStrata({"omarchy-u": c}, {"omarchy-u"}) as f:                 # unchanged: stopped as before
            with contextlib.redirect_stdout(io.StringIO()):
                sp.stop()
            assert f.stopped == ["omarchy-u"]
        with contextlib.redirect_stdout(io.StringIO()) as out:
            assert not sp.stop_exact("omarchy-u", {"state": "ready"})          # nothing to pin: nothing stopped
        assert "left alone" in out.getvalue()
    finally:
        (sp.PROFILES, sp.RUNTIME, sp.CONFIGS), sp.STARTED = real, real_started

# autostart_due: "yes" once per login, and only when nothing runs; a shell restart or a second monitor asks again in vain
with tempfile.TemporaryDirectory() as d:
    real_env, real_started, sp.STARTED = dict(os.environ), sp.STARTED, Path(d) / "started.json"
    def due(running, stale=False):
        with FakeStrata({"omarchy-a": "/s/a.json", "mine": "/s/b.json"}, running) as f:
            if stale:
                sp.strata_json = lambda *a: {"state": "stale"} if a[:2] == ("runtime", "status") else f.json(*a)
            with contextlib.redirect_stdout(io.StringIO()) as out:
                sp.autostart_due()
            return out.getvalue().strip()
    try:
        def login(n):
            os.environ.update(XDG_RUNTIME_DIR=str(Path(d) / n), HYPRLAND_INSTANCE_SIGNATURE="h/../1")
            Path(d, n).mkdir()
        login("1")
        assert due({}) == "yes" and due({}) == ""
        assert (Path(d) / "1" / "strata-control-login-h1").stat().st_mode & 0o7777 == 0o1600   # owner only, kept by cleaners
        os.environ["HYPRLAND_INSTANCE_SIGNATURE"] = "h2"                 # logged out and in before the folder was emptied
        assert due({}) == "yes" and due({}) == ""
        login("2")
        assert due({"mine"}) == "" and due({}) == ""                     # a server runs, also one not ours: not later either
        login("3")
        assert due({"mine": "?"}) == ""                                  # no status: not taken as stopped
        login("4")
        assert due({}, stale=True) == "yes"                              # the PC was shut down with a model running
        os.environ["XDG_RUNTIME_DIR"] = str(Path(d) / "missing")
        assert due({}) == ""
        del os.environ["XDG_RUNTIME_DIR"]
        assert due({}) == ""
    finally:
        sp.STARTED = real_started
        os.environ.clear()
        os.environ.update(real_env)

# a server this tool launched is its own while it loads, before it has an instance id: by the marker in its host's
# environment, which no other server has
with tempfile.TemporaryDirectory() as d:
    real_started, sp.STARTED = sp.STARTED, Path(d) / "s" / "started.json"
    host = subprocess.Popen(["sleep", "60"], env={**os.environ, sp.LAUNCH_ENV: "m1"})
    try:
        st = {"state": "starting", "owner_id": "o", "host_pid": host.pid}
        while b"sleep" not in Path(f"/proc/{host.pid}/cmdline").read_bytes():
            time.sleep(0.01)
        assert not sp.mine("omarchy-a", st)
        sp.remember("omarchy-a launch", "m1")
        assert sp.mine("omarchy-a", st) and not sp.mine("omarchy-b", st)
        assert not sp.mine("omarchy-a", {**st, "host_pid": os.getpid()}) and not sp.mine("omarchy-a", {"state": "starting"})
        sp.remember("omarchy-a", "i1")
        assert sp.mine("omarchy-a", {"instance_id": "i1"}) and sp.started()["omarchy-a launch"] == "m1"
        assert sp.STARTED.stat().st_mode & 0o777 == 0o600
        for body in ("[]", "3", "null", "{broken"):
            sp.STARTED.write_text(body)
            assert sp.started() == {} and not sp.mine("omarchy-a", st), body
    finally:
        host.kill()
        host.wait()
        sp.STARTED = real_started

# a start outlives the process the bar started: killing that one (a shell restart) leaves the start running, and losing
# its reader does not end it
with tempfile.TemporaryDirectory() as d:
    tool = Path(d) / "tool.py"
    text = Path(sp.__file__).read_text()
    fake = f"""def start(mid):
    import time
    print("starting", flush=True)
    time.sleep(1)
    print("more", flush=True)
    Path({str(Path(d) / "done")!r}).write_text(mid)
    sys.exit(7)


if __name__ == "__main__":"""
    assert text.count('if __name__ == "__main__":') == 1
    tool.write_text(text.replace('if __name__ == "__main__":', fake))
    p = subprocess.Popen([sys.executable, str(tool), "start", "m"], stdout=subprocess.PIPE)
    assert p.stdout.readline() == b"starting\n"
    p.kill()
    p.wait()
    p.stdout.close()
    for _ in range(100):
        if (Path(d) / "done").exists():
            break
        time.sleep(0.05)
    assert (Path(d) / "done").read_text() == "m"
    r = subprocess.run([sys.executable, str(tool), "start", "m"], capture_output=True, text=True)
    assert r.returncode == 7 and r.stdout == "starting\nmore\n", r

# no runtime status from Strata ("?"): never taken as stopped; stop, clean and start leave that profile alone
with tempfile.TemporaryDirectory() as d:
    real, real_started = (sp.PROFILES, sp.RUNTIME, sp.CONFIGS), sp.STARTED
    sp.PROFILES, sp.RUNTIME, sp.CONFIGS, sp.STARTED = Path(d) / "p", Path(d) / "r", Path(d) / "c", Path(d) / "s.json"
    for f in (sp.PROFILES, sp.RUNTIME, sp.CONFIGS):
        f.mkdir()
    try:
        c = str(sp.CONFIGS / "u.json")
        Path(c).write_text("{}")
        (sp.PROFILES / "omarchy-u.json").write_text(json.dumps({"source_config": c}))
        (sp.RUNTIME / "omarchy-u.server.log").write_text("")
        sp.STARTED.write_text("{}")
        with FakeStrata({"omarchy-u": c}, {"omarchy-u": "?"}) as f:
            assert sp.live({}) is None and sp.live({"state": "stopped"}) is False and sp.live({"state": "ready"})
            with contextlib.redirect_stdout(io.StringIO()) as out:
                sp.stop()
                sp.clean()
            assert f.stopped == [] and "no runtime status" in out.getvalue()
            assert (sp.PROFILES / "omarchy-u.json").exists() and (sp.RUNTIME / "omarchy-u.server.log").exists()
            assert sp.STARTED.exists()
            real_apply, real_checks = sp.apply, (sp.launch_python, sp.refusals)
            sp.apply, sp.launch_python, sp.refusals = lambda ids=None: set(ids), lambda: ("py", {}, "/s"), lambda *a: []
            real_plan, sp.start_plan = sp.start_plan, lambda name, will: ("0" * 16, "0" * 64, {})
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    sp.start("u")
                raise AssertionError("started with the state unknown")
            except SystemExit as e:
                assert "no runtime status" in str(e), e
            finally:
                sp.apply, (sp.launch_python, sp.refusals) = real_apply, real_checks
                sp.start_plan = real_plan
    finally:
        (sp.PROFILES, sp.RUNTIME, sp.CONFIGS), sp.STARTED = real, real_started

# crashed: told once, only for a server that ended on its own after the last start; a stop leaves no line
with tempfile.TemporaryDirectory() as d:
    real_env, real = dict(os.environ), (sp.STARTED, sp.RUNTIME, sp.strata_json)
    sp.STARTED, sp.RUNTIME, state = Path(d) / "started.json", Path(d), "stopped"
    os.environ["XDG_RUNTIME_DIR"] = d
    sp.strata_json = lambda *a: {"state": state}
    def told():
        with contextlib.redirect_stdout(io.StringIO()) as out:
            sp.crashed("m", wait=0)
        return out.getvalue().strip()
    def line(at, why):
        with open(Path(d) / "omarchy-m.host.log", "a") as f:
            f.write(time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(at))
                    + f" [strata runtime] profile omarchy-m: the server ended on its own{why}; this host leaves in 10 s\n")
    try:
        now = time.time()
        assert told() == ""                                                  # never started here
        sp.STARTED.write_text("{}")
        os.utime(sp.STARTED, (now, now))
        assert told() == ""                                                  # no host log
        line(now - 60, " (exit code 1)")
        assert told() == ""                                                  # from before the last start
        line(now, " (exit code -9)")
        assert told() == "The server ended on its own: exit code -9" and told() == ""
        line(now + 5, " (probe (x) failed)")
        assert told().endswith(": probe (x) failed") and told() == ""
        # a restart that fails is no crash: the bar of another monitor asks about the model that was ready before it
        sp.STARTED.write_text(json.dumps({"omarchy-m launch": "2", "omarchy-m ready": "1"}))
        os.utime(sp.STARTED, (now + 10, now + 10))
        line(now + 11, " (exit code 2)")
        assert told() == ""
        state = "stale"
        assert told() == ""
        state = "stopped"
        sp.STARTED.write_text(json.dumps({"omarchy-m launch": "3", "omarchy-m ready": "3"}))
        os.utime(sp.STARTED, (now + 20, now + 20))
        assert told() == ""                                                  # that line is from before this start was ready
        line(now + 21, " (exit code 3)")
        assert told().endswith("exit code 3") and told() == ""
        os.utime(sp.STARTED, (now + 60, now + 60))
        state = "stale"
        assert "killed" in told() and told() == ""
    finally:
        sp.STARTED, sp.RUNTIME, sp.strata_json = real
        os.environ.clear()
        os.environ.update(real_env)

# context: one value in the exact entry, the rest of the file as it was; refused when a later entry would win
with tempfile.TemporaryDirectory() as d:
    real = (sp.CONF, sp.PATCHES, sp.models, sp.apply)
    dots = Path(d) / "dotfiles.json"
    sp.CONF, sp.PATCHES = Path(d), Path(d) / "patches.json"
    sp.PATCHES.symlink_to(dots)
    src = Path(d) / "src.json"
    src.write_text(json.dumps({"args": ["--max-context", "32768"]}))
    sp.models, sp.apply = (lambda: [{"id": i, "source_config": str(src)} for i in ("m", "n")]), (lambda ids: set(ids))
    def ctx(mid, size):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            sp.set_context(mid, size)
        return out.getvalue()
    def refused(mid, size, why):
        before = dots.read_text()
        try:
            ctx(mid, size)
            assert False, (mid, size)
        except SystemExit as e:
            assert why in str(e), e
        assert dots.read_text() == before
    try:
        text = json.dumps({"*": {"profile": {"port": 1}, "args": {"--max-context": "8192"}}, "m": {"env": {"Ä": "1"}}}, indent=1, ensure_ascii=False) + "\n"
        dots.write_text(text)
        assert "65536" in ctx("m", "65536")
        new = json.loads(dots.read_text())
        assert list(new) == ["*", "m"] and new["m"] == {"env": {"Ä": "1"}, "args": {"--max-context": "65536"}}
        assert sp.PATCHES.is_symlink() and (Path(d) / "dotfiles.json.bak").read_text() == text
        assert "8192" in ctx("m", "default") and dots.read_text() == text                   # back to the byte
        ctx("n", "16384")
        assert list(json.loads(dots.read_text())) == ["*", "m", "n"]                        # a new entry goes last, so it wins
        assert "8192" in ctx("n", "default") and dots.read_text() == text
        for bad in ("0", "-1", "12x", "1e5", "٣٢٧٦٨", "99999999999", ""):
            refused("m", bad, "not a context size")
        refused("x", "65536", "unknown model")
        dots.write_text(json.dumps({"m": {}, "m*": {"args": {"--max-context": "4096"}}}))
        refused("m", "65536", "comes after")
        dots.write_text("{")
        refused("m", "65536", "patches.json")
        dots.unlink()
        ctx("m", "65536")
        assert json.loads(sp.PATCHES.read_text()) == {"m": {"args": {"--max-context": "65536"}}}
    finally:
        sp.CONF, sp.PATCHES, sp.models, sp.apply = real

# a missing strata command is named, not a traceback
p = subprocess.run([sys.executable, sp.__file__, "add-model"], env={**os.environ, "STRATA_CLI": "/nonexistent/strata"}, capture_output=True, text=True)
assert p.returncode == 1 and "Is Strata installed?" in p.stderr and "Traceback" not in p.stderr, p.stderr

# connect: address, model and context of the server that runs, the key in the environment only; nothing when none is ready
with tempfile.TemporaryDirectory() as d:
    real_env, real = dict(os.environ), (sp.profiles, sp.models, sp.status, sp.patched, sp.strata_json, sp.os.execvp)
    cfg = Path(d) / "c.json"
    ran = []
    sp.profiles, sp.models, sp.patched = (lambda: {}), (lambda: [{"id": "m", "name": "conf"}]), (lambda *a: cfg)
    sp.os.execvp = lambda f, a: ran.append(a[len(sp.STRATA):])
    def conn(state, snap, c):
        cfg.write_text(json.dumps(c))
        sp.status = lambda *a: {"state": state, "instance_id": "i", "api_url": "http://127.0.0.1:8095/"}
        sp.strata_json = lambda *a: {"snapshot": snap}
        with contextlib.redirect_stdout(io.StringIO()) as out:
            sp.connect("opencode")
        return ran.pop(), out.getvalue()
    try:
        a, out = conn("ready", {"instance": {"id": "i"}, "engine": {"model": "live", "max_context": 4096}},
                      {"args": ["--max-context", "8192"], "api_key": "s3cret"})
        assert a == ["connect", "opencode", "--url", "http://127.0.0.1:8095", "--model", "live", "--write", "--context", "4096",
                     "--key-env", "STRATA_CONTROL_API_KEY"], a
        assert os.environ["STRATA_CONTROL_API_KEY"] == "s3cret" and "s3cret" not in out and "8095/v1" in out
        a, out = conn("ready", {"instance": {"id": "other"}, "engine": {"model": "x", "max_context": 1}}, {"args": ["--max-context", "8192"]})
        assert "conf" in a and "8192" in a and "--key-env" not in a      # another server's snapshot says nothing about ours
        try:
            conn("starting", {}, {})
            assert False, "connected to a server that is not ready"
        except SystemExit as e:
            assert "No model is ready" in str(e)
    finally:
        sp.profiles, sp.models, sp.status, sp.patched, sp.strata_json, sp.os.execvp = real
        os.environ.clear()
        os.environ.update(real_env)

# apply: each version of a copy is a new file, never a rewrite, so a profile Strata does not list keeps its config;
# a copy changed by hand is left alone and that model is not applied
with tempfile.TemporaryDirectory() as d:
    real = (sp.CONFIGS, sp.PATCHES)
    sp.CONFIGS, sp.PATCHES = Path(d) / "c", Path(d) / "patches.json"
    src = Path(d) / "strata-m.json"
    src.write_text(json.dumps({"args": ["--native", "m.gguf"]}))
    try:
        with FakeStrata({}, {}) as f:
            sp.models = lambda: [{"id": "m", "source_config": str(src)}]
            sp.PATCHES.write_text(json.dumps({"m": {"args": {"--kv": "q8_0"}}}))
            with contextlib.redirect_stdout(io.StringIO()):
                assert sp.apply() == {"m"}
            first = Path(f.profs["omarchy-m"])
            assert sp.ours("omarchy-m", str(first)) and "q8_0" in first.read_text()
            assert first.stat().st_mode & 0o777 == 0o600
            body = first.read_text()
            sp.PATCHES.write_text(json.dumps({"m": {"args": {"--kv": "int8"}}}))
            with contextlib.redirect_stdout(io.StringIO()):
                assert sp.apply() == {"m"}
            second = Path(f.profs["omarchy-m"])
            assert second != first and first.read_text() == body and "int8" in second.read_text()
            assert ("profile", "use-config", "omarchy-m", "--from-config", str(second), "--quiet") in f.calls
            second_body = second.read_text()
            second.write_text(second_body.replace("m.gguf", "/new/version/m.gguf"))    # Strata's repair before a start
            with contextlib.redirect_stdout(io.StringIO()):
                assert sp.apply() == {"m"}                                   # not refused, and no new file: that copy as it is
            assert Path(f.profs["omarchy-m"]) == second and "/new/version/m.gguf" in second.read_text()
            assert len(list(sp.CONFIGS.iterdir())) == 2
    finally:
        sp.CONFIGS, sp.PATCHES = real
print("ok")
