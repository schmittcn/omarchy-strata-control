# Strata Control

An [Omarchy](https://omarchy.org) bar widget for [Strata](https://github.com/Niko1221/Strata), the local LLM server.
The icon shows whether a model is served. Click it to start and stop models, watch GPU, CPU and memory, follow the
log, update Strata, and keep your own model settings in one file that survives Strata updates.

This plugin is not part of Strata and not made by its authors; it drives Strata's own `strata` command.

![Strata Control: the model list and the mini monitor](preview.png)

## Quick start

1. Have Strata installed (see Strata's README). A model can come later: the popup's **Add model** sets one up.
2. Install and enable the plugin:

   ```sh
   omarchy plugin add https://github.com/schmittcn/omarchy-strata-control --enable
   ```

3. Click the new icon in the bar and click a model. It starts; the header turns to "Ready" when it answers.
   **Web UI** opens its chat page, **Monitor** shows what the GPU and CPU are doing, **Stop** frees the memory.

**Before you start:** the plugin only runs models on a Strata that meets its safety requirements (see
[Privacy](#privacy)): Strata 0.2.11 (2026-11-05) or newer. On an older Strata the plugin does not start the model,
and tells you why and what to change; updating Strata fixes it.

That is all you need. A model's context is at its right: click it to [pick another](#changing-the-context). For
everything else about how a model runs (port, VRAM headroom, sampling, ...), press **Edit** under "Your settings": see [Your model settings](#your-model-settings-patchesjson).

## What you need

| Needs | For | Without it |
|---|---|---|
| Omarchy with its shell (the Quickshell bar) | everything | - |
| Strata's `strata` command, 0.2.11 or newer | everything | the popup says the command is not found, or "No models found" |
| `python3` (the system one, no packages) | the helper `strata-profiles.py` | the popup says "No answer from strata-profiles.py: is python3 installed?" |
| `gum`, `wl-copy` (Omarchy ships both) | **Connect app**'s list, **Copy address** | name the app yourself: `strata-profiles connect opencode` |
| `findmnt`, `lsblk` (util-linux, on every Arch install) | the SSD bar in the mini monitor | the SSD bar is left out |
| ROCm (AMD) or `nvidia-smi` (NVIDIA) | the measured "in use" VRAM | no "in use" line; the estimate stays |
| a readable RAPL counter | CPU watts | "— W" (see [CPU power](#cpu-power)) |
| a Strata that meets the plugin's safety requirements (see [Privacy](#privacy)) | starting models | the model is not started, and the plugin says why |

**Edit** uses `$VISUAL` or `$EDITOR`, else nvim (which Omarchy ships).

## Using it

The bar icon is dim while no model runs, pulses while one starts, loads or stops, and is full when it is ready; its
tooltip names the model and its state.

![The popup without and with the mini monitor](screenshots/popup-and-monitor.png)

| Part of the popup | What it does |
|---|---|
| Header | The served model, its state (starting, ready, stopping) and port. **TUI Monitor** opens `strata monitor` in a terminal; **Web UI** opens the model's chat page in your browser. |
| Models | Every model Strata knows and your [variants](#variants-one-model-several-setups): id, name, the context it starts with, size, how much VRAM and RAM it takes on this PC and its space on disk. Click one (or arrows and Enter) to start it. While a model runs, it asks for a second click: the running one is stopped first, or restarted if it is the one you clicked. ✓ marks the served one, 󰏫 one your settings change, followed by what they set (its own entries first). The size at the right, e.g. "128K ▾", is its context: click it to [pick another](#changing-the-context). **Add model** opens Strata's own setup in a terminal: pick a model, it downloads it and does not start it. |
| Server | **Stop** frees GPU and RAM. **Monitor** opens the mini monitor. **Log** follows the server log in a terminal; with no model running, that of the last one that ran. **Connect app** sets up OpenCode, Codex, Claude Code, Cline and others for the running model ([more](#connecting-apps)); **Copy address** copies its API address. **Check for updates** only asks; when there is one, the button becomes **Install update**, which runs the update in a terminal. **Stop when idle** stops the model after that long without a request; Never keeps it running. **Start last used model at login** starts the model you last started in the popup, once after you log in. Turned on while a model runs, it takes that one. With no model remembered yet nothing starts at login; the popup says so until you start one there. |
| Your settings | **Edit** opens your settings file and applies it when you close the editor. **Apply** applies it now. **Help** shows the format. |
| Footer | Which Strata answers: version and install folder. |

Command output appears below the buttons; click it, or the same button again, to close it. Keys: arrows move through
the models, Enter starts one (twice while a model runs), right opens its context sizes (left and right move, Enter picks), Esc closes the popup. A popup taller
than the screen scrolls.

![Stop when idle and Start last used model at login](screenshots/start-at-login.png)

Loading a model takes minutes. If you close the popup meanwhile, a desktop notification says how the start ended:
ready, with a **Web UI** button, or why it did not start, with **Open log** when the server got far enough to write one.
When a running model's server ends without being stopped, a notification says so, with its exit code and **Open log**.

**Memory per model.** "13 GB VRAM + 27.5 GB RAM" is Strata's own estimate for this PC, the one `strata launch`
shows. A model Strata's catalog does not know gets the same formula on the size of its weights, marked `~`. Your
VRAM headroom settings are counted. The estimate assumes a 32K conversation memory, so long contexts need more VRAM
than it says (a 256K context with a q8_0 cache: about 3 GiB more). "disk" counts every file the model uses.
The running model gets one more line, "in use": what it really takes, measured from the GPU driver and the process.

**Mini monitor** (Monitor button). Updated every 2 seconds while it is open, nothing is polled while it is closed:

- VRAM per GPU with load, temperature and power, then RAM.
- CPU load, temperature and power.
- The drive with the model's weights: read speed and how busy it is. Strata reads from it while a model loads and
  when the weights do not fit in RAM.
- Prompt and generation speed now and their averages over the recent requests.
- Active, queued and the last four requests.

The bar itself checks the state every 30 seconds (setting below). With **Stop when idle** set, it also stops a model
nobody has used for a while; time in standby counts, so it may stop a model soon after you wake the PC.

The popup follows your Omarchy theme:

![The popup in Matte Black, Tokyo Night, Catppuccin Latte and Gruvbox](screenshots/themes.png)

**From the shell**, e.g. for a keybind:

```sh
omarchy-shell io.github.schmittcn.strata-control toggle    # also: open, close
omarchy-shell io.github.schmittcn.strata-control monitor   # open with the mini monitor
```

### Changing the context

Click the context at the right of a model ("128K ▾") and pick a size; it counts from the model's next start. The popup
offers the sizes Strata offers for that model, where Strata says. A longer context needs more VRAM than the estimate
shows, and a model may not start with one that does not fit.

![The context sizes of a model](screenshots/context-picker.png)

The choice is stored in [patches.json](#your-model-settings-patchesjson) as `--max-context` in the entry for that
model, so it survives updates and you can edit it there. The rest of the file keeps its content and order, only the
line breaks may change; the version before is kept as `patches.json.bak`. **Default** takes the model's own size out
again: then your pattern entries count (`"*"`, `"ornith-*"`), or else Strata's setup. When an entry further down in
the file sets the context for that model too, that one would win: the popup changes nothing and says so.

### Connecting apps

**Connect app** opens a terminal with the address and model name, and asks which app should use them. Strata's own
`strata connect` then shows the settings it would write, asks, and backs up a file it replaces. The app keeps the
model name and context it was given: connect it again after you switch to another model or change the context. If your
server has an `api_key`, the app's settings get it too.

Any other app that speaks the OpenAI API: **Copy address**, and as the model the name in the terminal.

## Widget settings

In the widget's entry in `~/.config/omarchy/shell.json`, or with `omarchy bar set`, e.g.
`omarchy bar set io.github.schmittcn.strata-control refreshIntervalSec 10 --json`. The idle stop also has a slider in
the popup, the start at login a switch.

| Setting | Default | Meaning |
|---|---|---|
| `refreshIntervalSec` | `30` | Seconds between state checks while the popup is closed. |
| `strataCommand` | `strata` | The strata command to use (see [A source checkout or fork](#a-source-checkout-or-fork)). |
| `updateCheckCommand` | empty | Command for **Check for updates**; empty means `strata update --check`. Output containing "update available" turns the button into **Install update**. |
| `updateCommand` | `strata update` | What **Install update** runs in a terminal. |
| `idleStop` | `false` | Stop the served model after `idleStopMinutes` without a request, to free GPU and RAM. A notification says so. |
| `idleStopMinutes` | `30` | Minutes without a request before `idleStop` stops the model. Loading it again takes minutes, so do not set it too low. |
| `autostart` | `false` | Start `autostartModel` once after you log in, unless a model already runs. A notification says how it ended. |
| `autostartModel` | empty | The model id to start. While `autostart` is on, the popup sets it to the last model you started there. |

The start at login is the same as a click on the model, with the same safety checks. It happens once per login: a shell
restart, a plugin update, unlocking the screen or waking from standby or hibernation starts nothing, and neither does
turning it on. If a model's start ever makes the PC unusable, set `autostart` to `false` in `shell.json` from a console
(Ctrl+Alt+F3).

## Your model settings: patches.json

Strata's setup and updates rewrite its run configs, so settings you change there by hand get lost. This plugin keeps
yours in `~/.config/strata/patches.json` and lays them over Strata's configs every time a model starts.

With an empty file (the default) models run exactly as Strata set them up.

**Example.** Serve every model on port 8095, give the Coder models a shorter context and their own sampling, and
leave 2 GiB of VRAM free for the desktop:

```json
{
  "*": {
    "profile": {"port": 8095}
  },
  "coder-*, swift-*": {
    "args": {"--vram-reserve-mib": "2700"}
  },
  "coder-*": {
    "args": {"--max-context": "131072"},
    "set": {"sampling": {"temperature": 0.6, "top_p": 0.95, "top_k": 20}}
  }
}
```

Keys are model ids from `strata models list`, with `*` wildcards; several are separated by commas. Every matching
entry applies, top to bottom, so put general entries first and specific ones after.

| Part | What it changes |
|---|---|
| `args` | Engine arguments. `"--flag": "value"` sets or adds the flag, `true` adds a flag without value, `null` or `false` removes it. |
| `env` | Environment variables of the server; `null` removes one. |
| `set` | Top-level config keys (`sampling`, `vision`, ...), replaced whole; `null` removes the key. |
| `profile` | Serving settings: `host`, `port`, `parallel`, `batch_groups`, `max_queue`, `queue_timeout`, `offline`, `batch_telemetry`. |

Which engine arguments exist depends on the model; Strata's
[docs/DETAILS.md](https://github.com/Niko1221/Strata/blob/main/docs/DETAILS.md) lists them, and
`strata models inspect <id>` names a model's run config with its current ones.

After **Edit** the change is applied when you close the editor; start the model again to use it. If you change the file
with another editor, press **Apply**: until then the list shows the old context and sizes.

A mistake in the file (a misspelled part such as `"arg"`, an unknown `profile` setting, a flag without its leading
`-`, a list where an object belongs) stops Apply and model starts with a list of what is wrong; nothing is applied
until it is fixed.

### Variants: one model, several setups

An entry with `"base"` adds a model of its own: its key is the new id, and it starts from the base model's config.
Use it to keep setups of the same weights side by side, for example a long context for big documents and a shorter one
that leaves the VRAM to the model's experts for faster answers:

```json
{
  "ornith-iq4_xs-128k": {
    "base": "ornith-iq4_xs",
    "args": {"--max-context": "131072", "--expert-vram": "7.9"}
  }
}
```

![A variant in patches.json and in the model list](screenshots/variants.png)

The variant shows up in the popup after the installed models, and `strata-profiles start ornith-iq4_xs-128k` starts it.
It uses the base's files, so it takes no extra disk space, and it serves the same model name, so connected apps keep
working when you switch.

- Patterns match a variant like any id (`ornith-*` changes both), so put the variant after them. An entry for the base's
  exact id does not reach the variant.
- The id may hold letters, digits, `.`, `_` and `-`. One that Strata's profile names cannot tell from another model's
  (they are lower case, without dots, and cut to 64 characters) is refused, or not listed when that model is installed.
- A base that is not installed adds nothing. Stop a variant before you remove its entry: the popup no longer shows it
  afterwards (`strata-profiles stop` still stops it).

### Leaving VRAM for the desktop

A model that fills the graphics memory leaves the desktop no room: the mouse and windows can stutter. Two arguments
keep VRAM free:

- `--vram-reserve-mib N` (most models: Qwen3.8 Coder, Swift, ...): VRAM kept free when the engine sizes its expert
  cache. The engine allocates a few hundred MiB more afterwards (about 650 MiB on a 16 GB card), so for 2 GiB really
  free set about 2700.
- `--expert-vram GiB` (Qwen3.6-35B-A3B models, `"arch": "qwen35moe"` in the run config): these ignore the
  reserve and fill the VRAM. The value caps the experts' share; lower leaves more room but answers slower. The engine
  log (`strata-<id>.log` in the Strata folder) shows the VRAM free before the experts ("... GiB of VRAM free"). For
  N GiB left free: cap = that figure − N − about 0.5 (0.7 with the picture reader on). Check with the mini monitor.

### How it works

**Apply** (also done right before a model starts) copies each run config to `~/.config/strata/configs/<id>-<hash>.json`
with your settings on top, and points a Strata profile named `omarchy-<id>` at that copy. Models stop with
`strata runtime stop --profile omarchy-<id>`. They start through Strata's management bridge
(`python -m strata_control.management`, the way Strata's desktop app starts a profile): the plugin asks Strata for its
start plan, checks exactly the run config bytes that plan names, and starts with the plan's profile revision and
source digest pinned, so Strata refuses the start if either changed after the check (also when it starts again on the
previous engine). The next start applies again. The plugin writes a copy once and never changes
or deletes it: new settings make a new copy (its name carries a hash of what it was generated from), so a profile
elsewhere that uses an older copy keeps working. Strata itself may rewrite a copy before a start, when a path in it
names a version folder an update removed; the same settings then keep using that copy as Strata left it. Old copies are
a few KB each.

A profile is the plugin's only when it is named `omarchy-<id>` and points at one of the plugin's copies for that same
model (`configs/<id>-<hash>.json`, or `configs/<id>.json` from before 0.3.7). Any other is yours: the plugin leaves it alone, says so, does not start that model, and never shows
it as running or stops it (Start of another model, Stop, idle stop). It decides this from `strata profile list`, so it
looks at the profiles Strata really uses, also when `STRATA_PROFILE_DIR` moves them. A running server counts as the
plugin's only when the plugin started it (Start, from the bar or `strata-profiles start`). One the plugin did not start
is never shown, stopped or signalled, and Start refuses to run over it: also one started with
`strata runtime start --profile omarchy-<id>` from a terminal, and one from an identical profile in another
`STRATA_PROFILE_DIR` (Strata gives both the same revision, so nothing else tells them apart). Every stop names the
owner and instance the plugin checked (`strata runtime stop --if-owner-id --if-instance-id`), so a server that took
that one's place is left running. Start follows its launch for as long as Strata runs it, also when Strata's own
start command stops waiting, and through every owner the start creates (after a failed start on an engine an update
brought, Strata starts the model again on the previous one, in the same command): each server is checked before it
serves, or that launch is stopped. A start runs on its own, so it ends properly also when the shell restarts meanwhile. When Strata does
not report whether a server runs, the plugin does not guess "stopped": Start, Stop and `clean` leave that profile alone.

## A source checkout or fork

`strata runtime` serves the code of the strata command's own Strata copy. If you run Strata from a git checkout, point
the plugin at that checkout's folder:

```json
"strataCommand": "/path/to/Strata"
```

The plugin finds the command and the checkout's Python in it, in either layout: `terminal/bin/strata` and
`terminal/.venv` (Strata 0.2.16 and newer) or `bin/strata` and `.venv` (older). A full command works too (absolute
paths, `~` is not expanded):

```json
"strataCommand": "env STRATA_PYTHON=/path/to/Strata/terminal/.venv/bin/python /path/to/Strata/terminal/bin/strata"
```

A command written before 0.2.16 (`/path/to/Strata/.venv/bin/python /path/to/Strata/bin/strata`) keeps working after
the update: paths that moved into `terminal/` are followed there.

The footer shows which version answers. For a fork kept on top of upstream, point the update buttons at your own
script, e.g. one that rebases onto upstream, rebuilds and runs `strata-profiles apply`:

```json
"updateCheckCommand": "my-strata-update --check",
"updateCommand": "my-strata-update"
```

## CPU power

Linux lets only root read the CPU's energy counter (RAPL), because of the Platypus side channel
(CVE-2020-8694/8695), so the monitor shows "— W" by default. You can make it readable for the `wheel` group, which
the Omarchy user is in, knowing that every program you run can then read the CPU's energy use (other accounts and
system services cannot). As root:

```sh
# until the next boot
chgrp wheel /sys/class/powercap/intel-rapl:0/energy_uj && chmod g+r /sys/class/powercap/intel-rapl:0/energy_uj
# every boot
echo 'SUBSYSTEM=="powercap", ACTION=="add", RUN+="/usr/bin/chgrp wheel /sys%p/energy_uj", RUN+="/usr/bin/chmod g+r /sys%p/energy_uj"' > /etc/udev/rules.d/90-rapl-read.rules
```

## Privacy

- The patched run configs in `~/.config/strata/configs/` can hold your server's `api_key`; the plugin keeps them
  readable by you only (0600 in a 0700 folder), like Strata's own profiles.
- **What the plugin requires of Strata.** The plugin runs Strata as it is and does not change Strata's code or
  packages; it is maintained separately from Strata (report problems in Strata to Strata, see its
  [security policy](https://github.com/Niko1221/Strata/security/policy)). But it only keeps a model running
  when the Strata that serves it is safe on these points. It checks them **before it starts anything**, in the code
  and the Python the server will run on: the folder and interpreter of your `strata` command, which `strata runtime`
  starts the server with (they can differ from the folder your models are in). If one fails, nothing is started, the
  model that runs keeps running, and the plugin says why. The checks run once more on the server process that
  actually starts, in case it is not the one expected: the moment it exists it is frozen (its whole process group:
  server, engine and picture reader), so it answers nothing meanwhile, and it continues only when they all pass; if
  one fails, or the server already listens on its port, it is killed. Required:

  | Requirement | Why | Fixed in Strata by | Your way out on an older Strata |
  |---|---|---|---|
  | The web page only fills in a question from a `/?q=...` link, it does not send it | Any page can link there; the request would carry the browser's saved API key and its MCP tools | [Niko1221/Strata#4221](https://github.com/Niko1221/Strata/pull/4221) | update Strata |
  | With the picture reader on (`"vision"` in the run config): Pillow 13.0.0 or newer, or no Pillow, in the server's Python | Pillow before 13 has known image-decoding vulnerabilities ([GHSA-78g4-xqwv-q3g8](https://github.com/python-pillow/Pillow/security/advisories/GHSA-78g4-xqwv-q3g8) and others) | [Niko1221/Strata#4220](https://github.com/Niko1221/Strata/pull/4220) | update Pillow in your Strata's environment (a source checkout's `.venv`, Python 3.11+), or turn the picture reader off for the model: `"set": {"vision": null}` in patches.json |
  | With image generation on (`"images"`): prompts go to `sd-cli` in a private file | On the command line, other accounts on this PC can read them ([#4202](https://github.com/Niko1221/Strata/issues/4202)) | [Niko1221/Strata#4204](https://github.com/Niko1221/Strata/pull/4204) | turn image generation off (`setup --images no`) |

  Strata 0.2.11 (2026-11-05, Control 0.1.57) has all three fixes; its packages ship Pillow 13.0.0. A source checkout on
  Python 3.10 stays on Pillow 12.3.0 and is refused with the picture reader on.

## The helper from a terminal

The popup's work is done by `strata-profiles.py` in the plugin folder, which also runs on its own:

```sh
ln -s ~/.config/omarchy/plugins/io.github.schmittcn.strata-control/strata-profiles.py ~/.local/bin/strata-profiles
```

```
strata-profiles apply [ID..]   apply your settings (all models by default)
strata-profiles start ID       stop what runs, apply ID, start it and wait until it is ready (Ctrl+C: it goes on starting)
strata-profiles stop           stop the running model
strata-profiles idle-stop MIN  stop the running model if it has had no request for MIN minutes
strata-profiles edit           create patches.json if missing and print its path
strata-profiles info           JSON: models and their state
strata-profiles details        JSON: strata version, size and memory per model
strata-profiles status         JSON: server snapshot plus CPU
strata-profiles autostart-due  "yes" once per login, when no model runs (for "Start last used model at login")
strata-profiles crashed ID     why ID's server ended on its own, told once (for the notification)
strata-profiles update-check   is there a newer Strata?
strata-profiles context ID N   give a model a context of N tokens ("default": no own size)
strata-profiles connect [APP]  set up an app for the running model (asks which, and before it writes)
strata-profiles add-model      Strata's own setup for another model, without starting it
strata-profiles clean          stop and remove the plugin's profiles and logs (configs and patches.json stay)
```

`STRATA_CLI` picks the strata command, as `strataCommand` does in the plugin.

## Files

| Path | What |
|---|---|
| `~/.config/strata/patches.json` | Your settings. |
| `~/.config/strata/patches.json.bak` | Your settings before the last context picked in the popup. |
| `~/.config/strata/configs/<id>-<hash>.json` | The patched run configs (a new one per change by Apply; do not edit: the same settings keep using the copy as it is). Readable by you only, like Strata's own profiles: a run config can hold the server's `api_key`. |
| `~/.config/strata/profiles/omarchy-<id>.json` | The plugin's Strata profiles, one per model. |
| `~/.local/state/strata/runtime/omarchy-<id>.server.log` | The server log (**Log**). |
| `strata-<id>.log` in the Strata folder | The engine log: placement, VRAM, speed. |
| `~/.local/state/strata-control/started.json` | The servers the plugin started (owner-only): the only ones it shows, stops or signals. |
| `$XDG_RUNTIME_DIR/strata-control-login-<session>` | An empty mark: the start at login was decided in this session. Gone after logout. |
| `$XDG_RUNTIME_DIR/strata-control-crash-<profile>-<time>` | An empty mark: that crash was told. Gone after logout. |
| `~/.config/omarchy/shell.json` | The widget settings. |

## Troubleshooting

- **"No models found".** `strata models list` (or your `strataCommand`) finds no model; set one up with **Add model**.
- **A model shows "files incomplete" or does not start.** **Log**, or `strata models inspect <id>` to check its files.
  "files incomplete" is about Strata's own config: a model that gets its engine from your settings (`"exe"`) can show it
  and still run.
- **Nothing starts at login.** It starts once per login, only when no model runs and the popup knows which one: with the
  switch on, start the model there once. Turning the switch on takes effect at the next login.
- **"... not this tool's" when starting a model.** A profile named `omarchy-<id>` exists and points elsewhere. Move its
  file out of `~/.config/strata/profiles/` (`strata profile` has no delete) and press Apply.
- **A model is missing that `strata` in a terminal shows** (or the other way round): the plugin uses another Strata
  copy than your terminal; set `strataCommand`.

Anything else, or an idea: [open an issue](https://github.com/schmittcn/omarchy-strata-control/issues) with what you
clicked, what the popup showed, and the output of `strata --version`.

## Remove

First stop the model and remove what the plugin made in Strata's folders, then the plugin:

```sh
python3 ~/.config/omarchy/plugins/io.github.schmittcn.strata-control/strata-profiles.py clean
omarchy plugin remove io.github.schmittcn.strata-control
```

`clean` stops a running model and removes the plugin's `omarchy-*` profiles and their server logs. It keeps your
`patches.json`, every profile that is yours (see [How it works](#how-it-works)), any profile whose state Strata does not
report, and the patched configs in `~/.config/strata/configs/`: a profile in another Strata profile folder may use them,
and the plugin cannot see those. Its last line gives the command to remove that folder once nothing uses it. Without `clean`, a running model keeps running and those files stay (see [Files](#files)).

## Development

- Clone into `~/.config/omarchy/plugins/io.github.schmittcn.strata-control` (a symlinked plugin folder fails to load
  with "File name case mismatch"; link the other way round to work on it from elsewhere), then
  `omarchy-shell shell rescanPlugins` and `omarchy plugin enable io.github.schmittcn.strata-control`.
- Saving reloads the plugin, but Qt can keep old QML cached: `omarchy restart shell`.
- `python3 test_strata_profiles.py` checks the patch rules; `omarchy-plugin-validate .` the manifest.

## License

Apache License 2.0, see [LICENSE](LICENSE).
