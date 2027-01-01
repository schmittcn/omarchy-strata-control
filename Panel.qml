import QtQuick
import QtQuick.Controls as Controls
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// Strata in the bar: the icon shows whether a model is served, the popup lists
// the installed models and the server actions. strata-profiles.py does the
// work: it runs each model as a `strata runtime` profile on a config patched
// with your own settings (~/.config/strata/patches.json).
Panel {
  id: root
  moduleName: "io.github.schmittcn.strata-control"
  ipcTarget: "io.github.schmittcn.strata-control"
  // own IpcHandler below (one per target): the base's calls plus `monitor`
  manageIpc: false

  readonly property string pluginDir: Qt.resolvedUrl(".").toString().replace("file://", "")
  readonly property string tool: pluginDir + "strata-profiles.py"
  readonly property string strataCommand: setting("strataCommand", "strata")
  readonly property string updateCommand: setting("updateCommand", "strata update")
  readonly property string updateCheckCommand: setting("updateCheckCommand", "")   // empty: `strata update --check`, summed up
  readonly property bool idleStop: setting("idleStop", false) === true
  readonly property int idleStopMinutes: Math.max(1, Number(setting("idleStopMinutes", 30)))
  readonly property bool autostart: setting("autostart", false) === true
  readonly property string autostartModel: String(setting("autostartModel", ""))   // the last one started here
  property bool updateAvailable: false   // the last check said so: the Update button installs instead of checking
  readonly property color fg: bar ? bar.foreground : Commons.Color.foreground
  readonly property string fontName: bar ? bar.fontFamily : Style.font.family

  property var models: []          // [{ id, name, context, status, state, url }]
  property string patchesPath: ""
  property string errorText: ""
  property string runningCmd: ""
  property string outputCmd: ""     // label of the command whose output is shown
  property var outputLines: []
  property var details: ({})       // strata-profiles details: version, per-model sizes and memory split
  property bool monitorOpen: false
  property var snapshot: ({})      // strata status, polled while the mini monitor is open
  property int cursor: 0
  property bool cursorActive: false
  property string armed: ""         // the model a second click would start over the running one
  property string editing: ""       // the model whose context sizes are shown
  property int sizeCursor: 0        // the keyboard's place in them
  property real pickedAt: 0         // when a model was last clicked
  property string notifyReady: ""  // a start of this model ended well: notify once info shows its URL

  property string wasReady: ""     // the model last seen ready: when it is gone, ask whether it crashed
  property real startedAt: 0       // when the last start was asked for
  property var failedStart: null   // { id, text } of a start that failed: told once info knows whether it wrote a log

  // what Log opens: the running model's log, else the one written last, e.g. of a model that crashed or did not start
  readonly property var logModel: {
    if (active) return active
    var last = null
    for (var i = 0; i < models.length; i++) if (models[i].log_time > (last ? last.log_time : 0)) last = models[i]
    return last
  }

  // the model that is not stopped (starting, ready, stopping), if any
  readonly property var active: {
    for (var i = 0; i < models.length; i++) if (models[i].state !== "stopped") return models[i]
    return null
  }
  readonly property bool ready: active !== null && active.state === "ready" && runningCmd.indexOf("Starting ") !== 0
  readonly property string statusText: runningCmd !== "" ? runningCmd
    : errorText !== "" ? errorText
    : active === null ? "Stopped"
    : active.state === "ready" ? "Ready · port " + active.url.split(":").pop()
    : active.state.charAt(0).toUpperCase() + active.state.slice(1)

  // Commands for the floating terminal carry the same STRATA_CLI as the inline ones.
  function inTerminal(cmd) {
    Quickshell.execDetached(["omarchy-launch-floating-terminal-with-presentation",
      "export STRATA_CLI=" + Util.shellQuote(strataCommand) + "; " + cmd])
    close()
  }

  function toolInTerminal(args) { inTerminal("python3 " + Util.shellQuote(tool) + " " + args) }

  function contextLabel(tokens) {
    var n = Number(tokens || 0)
    return n >= 1048576 && n % 1048576 === 0 ? n / 1048576 + "M" : n >= 1024 ? Math.round(n / 1024) + "K" : ""
  }

  function refresh() { if (!info.running) info.running = true }

  // Like Keybloom and the shell's Clock: keep the entry's other fields, replace ours, write through the shell's scoped
  // API (it can only touch this widget's entry, and the widget is not reloaded)
  function saveSettings(values) {
    var entry = {}
    for (var k in settings) if (k !== "id") entry[k] = settings[k]
    for (var v in values) entry[v] = values[v]
    settings = entry
    if (bar && bar.shell && typeof bar.shell.updateEntryInline === "function") bar.shell.updateEntryInline(moduleName, entry)
    else console.log("[strata-control] cannot write shell.json: the setting lasts for this session only")
  }

  // `action`: a button as [label, program, args...], or []
  function notify(headline, body, action) {
    Quickshell.execDetached(["omarchy-notification-send", "--app-name", "Strata Control", "-g", "󰧑", headline, body]
      .concat(action.length ? ["--action"].concat(action) : []))
  }

  function followLog(path) { return "tail -n 200 -F " + Util.shellQuote(path) }
  function logAction(m) { return ["Open log", "omarchy-launch-floating-terminal-with-presentation", followLog(m.log)] }
  function modelById(id) { return models.filter(function(x) { return x.id === id })[0] || null }

  // A ready model that is gone was stopped or crashed; the helper knows which. Not seen (no answer): keep waiting.
  function watchReady() {
    if (runningCmd.indexOf("Starting ") === 0 || runningCmd === "Stopping") { wasReady = ""; return }
    var m = modelById(wasReady)
    if (m && (m.state === "stopped" || m.state === "failed") && !crashProc.running) {
      crashProc.model = m
      crashProc.running = true
      wasReady = ""
    }
    if (active && active.state === "ready") wasReady = active.id
  }

  // A start takes minutes: say how it ended when the popup is no longer open to show it.
  function tellFailedStart() {
    if (!failedStart) return
    var m = modelById(failedStart.id)
    // refused before anything ran: no log of this start, the text says why
    if (!opened) notify(failedStart.id + " did not start", failedStart.text, m && m.log_time >= startedAt ? logAction(m) : [])
    failedStart = null
  }

  function parseInfo(raw) {
    try {
      var data = JSON.parse(String(raw || ""))
      models = data.models || []
      if (notifyReady !== "") {
        var m = modelById(notifyReady)
        // a poll already under way can still say "starting": wait for the next one
        if (m && m.state === "ready" && !opened)
          notify(m.id + " is ready", "Port " + m.url.split(":").pop(), ["Web UI", "xdg-open", m.url + "/"])
        if (!m || m.state === "ready" || m.state === "stopped") notifyReady = ""
      }
      patchesPath = data.patches || ""
      errorText = data.error ? String(data.error)
        : models.length === 0 ? "No models found: set one up with Add model" : ""
      watchReady()
    } catch (e) {
      // no JSON at all: the helper did not run (no python3) or crashed
      errorText = String(raw || "").trim() === "" ? "No answer from strata-profiles.py: is python3 installed?"
                                                 : "strata-profiles.py failed: run it in a terminal to see why"
    }
    tellFailedStart()
  }

  function rate(tps) { return tps ? Math.round(tps) + " tok/s" : "—" }

  // prompt and generation speed over the recent requests, weighted by time: freshly read prompt tokens (not the
  // reused cache) over prompt time, output tokens over decode time
  function averages(recent) {
    var list = recent || [], pt = 0, pms = 0, ot = 0, dms = 0, first = 0
    for (var i = 0; i < list.length; i++) {
      var r = list[i]
      if (r.prompt_ms > 0) { pt += Math.max(0, (r.prompt_tokens || 0) - (r.reused || 0)); pms += r.prompt_ms }
      if (r.decode_ms > 0) { ot += r.output_tokens || 0; dms += r.decode_ms }
      if (!first || r.time < first) first = r.time
    }
    return { n: list.length, prompt: pms > 0 ? pt / pms * 1000 : 0, gen: dms > 0 ? ot / dms * 1000 : 0,
             since: first ? Qt.formatTime(new Date(first * 1000), "HH:mm") : "" }
  }

  function gb(bytes) { return (Number(bytes || 0) / 1073741824).toFixed(1) }

  // "17.9 GB model · ~16 GB VRAM + 5.9 GB RAM · 18.8 GB disk"; ~ marks Strata's formula on a model its catalog lacks
  function sizeLine(id) {
    var d = (details.models || {})[id]
    if (!d) return ""
    var parts = [d.model_gb + " GB model"]
    if (d.vram_gb !== undefined) {
      var mem = (d.estimate ? "~" : "") + d.vram_gb + " GB VRAM + " + d.ram_gb + " GB RAM"
      parts.push(d.spill_gb > 0 ? mem + " + " + d.spill_gb + " GB from SSD" : mem)
    }
    parts.push(d.disk_gb + " GB disk")
    return parts.join(" · ")
  }

  // the running model's measured use: "in use: 13.2 GB VRAM · 50.2 GB RAM"
  function liveLine(m) {
    return m.vram_used_gb ? "in use: " + m.vram_used_gb + " GB VRAM · " + m.ram_used_gb + " GB RAM" : ""
  }

  function run(label, args) {
    if (proc.running) return
    // the same button again hides its output (Help, Apply, ...)
    if (outputCmd === label && outputLines.length > 0) { outputLines = []; outputCmd = ""; return }
    if (args[0] === "start") startedAt = Date.now() / 1000
    runningCmd = label
    outputCmd = label
    outputLines = []
    proc.command = ["python3", tool].concat(args)
    proc.running = true
  }

  // A click on a model (or Enter). While one runs this would stop it, work in progress included: ask for a second click.
  function pick(id) {
    if (proc.running) return
    // the second half of a double click and a held Enter are no answer to the question
    var now = Date.now(), again = now - pickedAt < 600
    pickedAt = now
    if (again && armed === id) return
    if (active !== null && armed !== id) { armed = id; disarm.restart(); return }
    armed = ""
    outputCmd = ""   // run() takes the same label again as "hide the output"
    run("Starting " + id, ["start", id])
  }

  // the sizes to offer for a model; 0: without one of its own
  function sizesOf(id) { return (((details.models || {})[id] || {}).contexts || [32768, 65536, 131072, 262144]).concat([0]) }
  function editContext(m) {
    editing = editing === m.id ? "" : m.id
    sizeCursor = Math.max(0, sizesOf(m.id).indexOf(Number(m.context)))
  }
  function setContext(id, size) {
    if (proc.running) return
    editing = ""
    outputCmd = ""
    run("Setting the context", ["context", id, size ? String(size) : "default"])
  }

  Timer { id: disarm; interval: 5000; onTriggered: root.armed = "" }

  function addOutput(line) {
    if (String(line).trim() === "") return
    // ponytail: keeps only the tail; full logs are in ~/.local/state/strata/runtime/
    outputLines = outputLines.concat([line]).slice(-12)
  }

  onActiveChanged: if (active === null) armed = ""
  onOpenedChanged: if (!opened) { armed = ""; editing = "" } else { refresh(); cursorActive = false; flick.contentY = 0; if (!detailsProc.running) detailsProc.running = true }

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  Process {
    id: info
    command: ["python3", root.tool, "info"]
    environment: ({ STRATA_CLI: root.strataCommand })
    stdout: StdioCollector { waitForEnd: true; onStreamFinished: root.parseInfo(text) }
  }

  IpcHandler {
    target: "io.github.schmittcn.strata-control"

    function open(): void { root.open() }
    function close(): void { root.close() }
    function show(): void { root.open() }
    function hide(): void { root.close() }
    function toggle(): void { root.toggle() }
    // omarchy-shell io.github.schmittcn.strata-control monitor: the popup with the mini monitor open
    function monitor(): void { root.monitorOpen = true; root.open() }
  }

  Process {
    id: detailsProc
    command: ["python3", root.tool, "details"]
    environment: ({ STRATA_CLI: root.strataCommand })
    stdout: StdioCollector { waitForEnd: true; onStreamFinished: { try { root.details = JSON.parse(text) } catch (e) {} } }
  }

  Process {
    id: statusProc
    command: ["python3", root.tool, "status"]
    environment: ({ STRATA_CLI: root.strataCommand })
    stdout: StdioCollector { waitForEnd: true; onStreamFinished: { try { root.snapshot = JSON.parse(text) } catch (e) { root.snapshot = {} } } }
  }

  Timer {
    interval: 2000
    running: root.opened && root.monitorOpen
    repeat: true
    triggeredOnStart: true
    onTriggered: if (!statusProc.running) statusProc.running = true
  }

  Process {
    id: proc
    environment: ({ STRATA_CLI: root.strataCommand, STRATA_UPDATE_CHECK: root.updateCheckCommand })
    stdout: SplitParser { onRead: function(line) { root.addOutput(line) } }
    stderr: SplitParser { onRead: function(line) { root.addOutput(line) } }
    onExited: function(exitCode) {
      if (root.runningCmd === "Checking for updates")
        root.updateAvailable = /update available/i.test(root.outputLines.join("\n"))
      if (root.runningCmd.indexOf("Starting ") === 0) {
        var id = root.runningCmd.slice(9)
        if (exitCode === 0) {
          root.notifyReady = id
          root.wasReady = id      // also when it ends before the next poll
          if (root.autostart && root.autostartModel !== id) root.saveSettings({ autostartModel: id })
        }
        else root.failedStart = { id: id, text: root.outputLines.slice(-4).join("\n") }
      }
      root.runningCmd = ""
      root.refresh()
    }
  }

  Timer {
    interval: (root.opened || root.runningCmd !== "" || (root.active && !root.ready) ? 3 : Math.max(2, Number(root.setting("refreshIntervalSec", 30)))) * 1000
    running: true
    repeat: true
    triggeredOnStart: true
    onTriggered: root.refresh()
  }

  // Start at login: asked at every load, also with the setting off, so that turning it on later and restarting the shell
  // starts nothing; the helper says yes once per login. The bar sets `settings` after the widget has loaded: wait for it.
  Process {
    id: autostartProc
    command: ["python3", root.tool, "autostart-due"]
    environment: ({ STRATA_CLI: root.strataCommand })
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: if (text.trim() === "yes" && root.autostart && root.autostartModel !== "")
        root.run("Starting " + root.autostartModel, ["start", root.autostartModel])
    }
  }

  Timer {
    interval: 3000
    running: true
    onTriggered: autostartProc.running = true
  }

  // Why a model that was ready is gone; no answer when it was stopped. Told also with the popup open.
  Process {
    id: crashProc
    property var model: null
    command: ["python3", root.tool, "crashed", model ? model.id : ""]
    environment: ({ STRATA_CLI: root.strataCommand })
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: if (text.trim() !== "") root.notify(crashProc.model.id + " crashed", text.trim(), root.logAction(crashProc.model))
    }
  }

  // Idle stop: once a minute while a model is ready, the helper stops it after idleStopMinutes without a request
  Process {
    id: idleProc
    command: ["python3", root.tool, "idle-stop", String(root.idleStopMinutes)]
    environment: ({ STRATA_CLI: root.strataCommand })
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: if (text.trim() !== "") {
        Quickshell.execDetached(["omarchy-notification-send", "--app-name", "Strata Control", "-g", "󰧑",
                                 "Strata model stopped", text.trim()])
        root.refresh()
      }
    }
  }

  Timer {
    interval: 60000
    running: root.idleStop && root.ready && root.runningCmd === ""
    repeat: true
    onTriggered: if (!idleProc.running) idleProc.running = true
  }

  // starting, loading or stopping: the bar icon pulses; dim when stopped, full when ready
  readonly property bool busy: (active !== null && !ready) || runningCmd.indexOf("Starting ") === 0 || runningCmd === "Stopping"

  // the pulse goes on this wrapper: the button's own opacity is bound to `dimmed`
  Item {
    id: pulse
    anchors.fill: parent

    SequentialAnimation on opacity {
      running: root.busy
      loops: Animation.Infinite
      alwaysRunToEnd: true
      NumberAnimation { to: 0.25; duration: 700; easing.type: Easing.InOutSine }
      NumberAnimation { to: 1.0; duration: 700; easing.type: Easing.InOutSine }
    }

    BarIconButton {
      id: button
      anchors.fill: parent
      bar: root.bar
      text: "󰧑"
      slotSize: Style.bar.statusSlot
      dimmed: !root.ready && !root.busy
      tooltipText: root.opened ? "" : "Strata: " + (root.active ? root.active.id + " (" + root.active.state + ")" : "stopped")
      onPressed: function(b) { root.toggle() }
    }
  }

  KeyboardPanel {
    id: panel
    anchorItem: button
    owner: root
    bar: root.bar
    open: root.opened
    focusTarget: keys
    contentWidth: panel.fittedContentWidth(Style.space(440))
    contentHeight: panel.fittedContentHeight(column.implicitHeight)

    PanelKeyCatcher {
      id: keys
      anchors.fill: parent
      onMoveRequested: function(dx, dy) {
        var m = root.models[root.cursor]
        if (!root.cursorActive) root.cursorActive = true
        else if (dy !== 0) { root.editing = ""; root.cursor = Math.max(0, Math.min(root.models.length - 1, root.cursor + dy)) }
        else if (m && root.editing !== m.id) { if (dx > 0) root.editContext(m) }
        else if (m && dx < 0 && root.sizeCursor === 0) root.editing = ""
        else if (m) root.sizeCursor = Math.min(root.sizesOf(m.id).length - 1, root.sizeCursor + dx)
        flick.showRow(root.cursor)
      }
      onActivateRequested: {
        var m = root.cursorActive ? root.models[root.cursor] : null
        if (m && root.editing === m.id) root.setContext(m.id, root.sizesOf(m.id)[root.sizeCursor])
        else if (m) root.pick(m.id)
      }
      onCloseRequested: root.close()
      onTabRequested: function(direction) { root.switchPanel(direction) }

      // Taller than the screen (many models, the monitor open): the popup scrolls, like Omarchy's agents panel
      Flickable {
        id: flick
        readonly property real reach: panel.padding - Style.space(4)   // the scroll bar sits in the popup's padding
        anchors.fill: parent
        anchors.rightMargin: -reach
        contentWidth: width
        contentHeight: column.implicitHeight
        clip: interactive
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.VerticalFlick
        interactive: contentHeight > height
        Controls.ScrollBar.vertical: Controls.ScrollBar { policy: Controls.ScrollBar.AsNeeded }

        // rows sliding under a resting pointer must not take the keyboard's selection: only a pointer that moved selects
        property point lastPointer: Qt.point(-1, -1)
        function pointerMoved(at) {
          var moved = Math.abs(at.x - lastPointer.x) > 1 || Math.abs(at.y - lastPointer.y) > 1
          if (moved) lastPointer = at
          return moved
        }

        function scrollTo(y) { contentY = Math.max(0, Math.min(contentHeight - height, y)) }
        // the keyboard's model in view; the first one with the header above it
        function showRow(index) {
          var row = modelRows.itemAt(index)
          if (!row || !interactive) return
          var top = row.mapToItem(column, 0, 0).y, margin = Style.space(8)
          if (index === 0) scrollTo(0)
          else if (top - margin < contentY) scrollTo(top - margin)
          else if (top + row.height + margin > contentY + height) scrollTo(top + row.height + margin - height)
        }

        Column {
          id: column
          width: flick.width - flick.reach
          spacing: Style.space(14)

          // ---------- Hero: icon · model / status ----------
          Item {
            width: parent.width
            implicitHeight: Math.max(heroIcon.implicitHeight, heroLabels.implicitHeight)

            Text {
              id: heroIcon
              text: "󰧑"
              color: root.fg
              opacity: root.ready ? 1 : 0.5
              font.family: root.fontName
              font.pixelSize: Style.font.display
              anchors.left: parent.left
              anchors.verticalCenter: parent.verticalCenter

              SequentialAnimation on opacity {
                running: root.runningCmd !== "" || (root.active !== null && !root.ready)
                loops: Animation.Infinite
                alwaysRunToEnd: true
                NumberAnimation { to: 0.25; duration: 700; easing.type: Easing.InOutSine }
                NumberAnimation { to: 1.0; duration: 700; easing.type: Easing.InOutSine }
              }
            }

            // the two things used most: the browser chat and the full terminal UI
            Row {
              id: heroButtons
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              spacing: Style.space(6)

              ActionButton {
                text: "TUI Monitor"; iconText: "󰆍"
                tooltipText: "strata monitor: the full terminal UI"
                onClicked: root.toolInTerminal("monitor")
              }
              ActionButton {
                text: "Web UI"; iconText: "󰖟"
                tooltipText: root.ready ? root.active.url : "No model is ready"
                enabled: root.ready
                onClicked: { Qt.openUrlExternally(root.active.url + "/"); root.close() }
              }
            }

            Column {
              id: heroLabels
              anchors.left: heroIcon.right
              anchors.leftMargin: Style.space(14)
              anchors.right: heroButtons.left
              anchors.rightMargin: Style.space(8)
              anchors.verticalCenter: parent.verticalCenter
              spacing: Style.space(2)

              Text {
                textFormat: Text.PlainText
                text: root.active ? root.active.id : "Strata"
                color: root.fg
                font.family: root.fontName
                font.pixelSize: Style.font.title
                font.bold: true
                elide: Text.ElideMiddle
                width: parent.width
              }

              Text {
                textFormat: Text.PlainText
                text: root.statusText.toUpperCase()
                color: Qt.darker(root.fg, 1.4)
                font.family: root.fontName
                font.pixelSize: Style.font.caption
                font.bold: true
                font.letterSpacing: 1.2
                elide: Text.ElideRight
                width: parent.width
              }
            }
          }

          PanelSeparator { foreground: root.fg }

          // ---------- Models ----------
          Column {
            width: parent.width
            spacing: Style.space(4)

            Item {
              width: parent.width
              implicitHeight: addModel.implicitHeight
              PanelSectionHeader {
                anchors.verticalCenter: parent.verticalCenter
                text: "MODELS"; foreground: root.fg; fontFamily: root.fontName
              }
              ActionButton {
                id: addModel
                anchors.right: parent.right
                text: "Add model"; iconText: "󰐕"
                fontSize: Style.font.caption; iconSize: Style.font.caption
                horizontalPadding: Style.space(8); verticalPadding: Style.space(3)
                tooltipText: "Strata's own setup in a terminal: pick and download a model"
                onClicked: root.toolInTerminal("add-model")
              }
            }

            // nothing to list: say why in full (the status line above only has room for the start of it)
            Text {
              visible: root.models.length === 0
              width: parent.width
              textFormat: Text.PlainText
              text: root.errorText !== "" ? root.errorText : "Asking strata…"
              color: root.fg
              opacity: 0.7
              font.family: root.fontName
              font.pixelSize: Style.font.bodySmall
              wrapMode: Text.Wrap
            }

            Repeater {
              id: modelRows
              model: root.models
              ModelRow {
                required property var modelData
                required property int index
                title: modelData.id
                // 󰏫: patches.json changes this model; what it names, as far as the row has room
                prompt: root.armed !== modelData.id || root.active === null ? ""
                  : root.active.id === modelData.id ? "Running. Click again to restart it"
                  : "Click again to stop " + root.active.id + " and start this"
                subtitle: [modelData.name, modelData.status !== "present" ? "files incomplete" : "",
                           (modelData.yours || []).length ? "󰏫 " + modelData.yours.join(", ") : ""]
                  .filter(function(s) { return s !== "" }).join(" · ")
                detail: root.sizeLine(modelData.id)
                live: root.liveLine(modelData)
                modelState: modelData.state
                hasCursor: root.cursorActive && root.cursor === index
                context: root.contextLabel(modelData.context)
                sizes: root.editing === modelData.id ? root.sizesOf(modelData.id) : []
                size: Number(modelData.context)
                sizeCursor: hasCursor ? root.sizeCursor : -1
                onContextClicked: root.editContext(modelData)
                onSizePicked: function(tokens) { root.setContext(modelData.id, tokens) }
                onClicked: root.pick(modelData.id)
                onPointed: function(at) { if (flick.pointerMoved(mapToItem(flick, at))) { root.cursorActive = true; root.cursor = index } }
              }
            }
          }

          PanelSeparator { foreground: root.fg }

          // ---------- Server ----------
          Column {
            width: parent.width
            spacing: Style.space(10)

            PanelSectionHeader { text: "SERVER"; foreground: root.fg; fontFamily: root.fontName }

            Flow {
              width: parent.width
              spacing: Style.space(6)

              ActionButton {
                text: "Stop"; iconText: "󰓛"
                tooltipText: "Stop the running model and free GPU and RAM"
                enabled: root.active !== null && root.runningCmd === ""
                onClicked: root.run("Stopping", ["stop"])
              }
              ActionButton {
                text: "Monitor"; iconText: "󰄪"
                tooltipText: "Mini monitor: GPU, memory, speed and requests"
                selected: root.monitorOpen
                onClicked: root.monitorOpen = !root.monitorOpen
              }
              ActionButton {
                text: "Log"; iconText: "󰦪"
                tooltipText: root.active || !root.logModel ? "Follow the server log" : "Server log of " + root.logModel.id + ", the last one that ran"
                enabled: root.logModel !== null
                onClicked: root.inTerminal(root.followLog(root.logModel.log))
              }
              ActionButton {
                text: "Connect app"; iconText: "󰌘"
                tooltipText: root.ready ? "Set up OpenCode, Claude Code, Codex, ... for this model (asks before it writes)" : "No model is ready"
                enabled: root.ready
                onClicked: root.toolInTerminal("connect")
              }
              ActionButton {
                text: copied.running ? "Copied" : "Copy address"; iconText: copied.running ? "󰄬" : "󰆏"
                tooltipText: root.ready ? root.active.url + "/v1, for any app that speaks the OpenAI API" : "No model is ready"
                enabled: root.ready
                onClicked: { Quickshell.execDetached(["wl-copy", "--", root.active.url + "/v1"]); copied.restart() }
                Timer { id: copied; interval: 2000 }
              }
              ActionButton {
                text: root.updateAvailable ? "Install update" : "Check for updates"
                iconText: root.updateAvailable ? "󰏗" : "󰚰"
                selected: root.updateAvailable
                tooltipText: root.updateAvailable ? "Runs in a terminal: " + root.updateCommand
                                                  : "Only checks; nothing is installed"
                enabled: root.runningCmd === ""
                onClicked: {
                  if (!root.updateAvailable) { root.run("Checking for updates", ["update-check"]); return }
                  root.updateAvailable = false
                  root.inTerminal(root.updateCommand)
                }
              }
            }

            // Stop when idle: fixed stops, equally spaced; the far left is "never" (idleStop off, the minutes kept)
            Column {
              id: idleBox
              readonly property var stops: [0, 5, 10, 15, 20, 30, 45, 60, 90, 120, 180, 240]
              readonly property int liveMin: idleSlider.dragging ? stops[Math.round(idleSlider.liveValue)]
                                                                 : (root.idleStop ? root.idleStopMinutes : 0)
              function label(min) { return min === 0 ? "Never" : min < 60 || min % 60 ? min + " min" : min / 60 + " h" }
              function nearest(min) {   // a value set by hand may sit between stops
                var best = 0
                for (var i = 0; i < stops.length; i++) if (Math.abs(stops[i] - min) < Math.abs(stops[best] - min)) best = i
                return best
              }
              width: parent.width
              spacing: Style.space(4)

              Item {
                width: parent.width
                implicitHeight: idleTitle.implicitHeight
                Text {
                  id: idleTitle
                  text: "Stop when idle"
                  color: root.fg
                  font.family: root.fontName
                  font.pixelSize: Style.font.bodySmall
                }
                Text {
                  anchors.right: parent.right
                  anchors.verticalCenter: parent.verticalCenter
                  text: idleBox.label(idleBox.liveMin)
                  color: root.fg
                  font.family: root.fontName
                  font.pixelSize: Style.font.bodySmall
                  font.bold: true
                }
              }
              Text {
                width: parent.width
                textFormat: Text.PlainText
                text: idleBox.liveMin === 0 ? "The model keeps running until you stop it"
                  : "Stopped after " + idleBox.label(idleBox.liveMin) + " without a request, to free GPU and RAM"
                color: root.fg
                opacity: 0.6
                font.family: root.fontName
                font.pixelSize: Style.font.caption
                wrapMode: Text.Wrap
              }
              PanelSlider {
                id: idleSlider
                bar: root.bar
                width: parent.width
                minimum: 0
                maximum: idleBox.stops.length - 1
                step: 1
                integer: true
                tickCount: idleBox.stops.length
                value: root.idleStop ? idleBox.nearest(root.idleStopMinutes) : 0
                onReleased: function(v) {
                  var min = idleBox.stops[Math.round(v)]
                  root.saveSettings(min === 0 ? { idleStop: false } : { idleStop: true, idleStopMinutes: min })
                }
              }
            }

            Toggle {
              width: parent.width
              label: "Start a model at login"
              description: !root.autostart ? "No model starts by itself"
                : root.autostartModel !== "" ? root.autostartModel + ", the last one you started here"
                : "The next model you start here"
              checked: root.autostart
              foreground: root.fg
              fontFamily: root.fontName
              titleSize: Style.font.bodySmall
              onClicked: root.saveSettings({ autostart: !root.autostart,
                                             autostartModel: root.active ? root.active.id : root.autostartModel })
            }
          }

          // ---------- Mini monitor: one `strata status` snapshot every 2 s while open ----------
          Column {
            id: monitor
            visible: root.monitorOpen
            width: parent.width
            spacing: Style.space(8)

            readonly property var s: root.snapshot || {}
            readonly property bool live: !!(s.instance && s.instance.state)
            readonly property var rates: s.rates || {}
            readonly property var work: s.work || {}

            PanelSeparator { foreground: root.fg }

            Item {
              width: parent.width
              implicitHeight: monHeader.implicitHeight
              PanelSectionHeader { id: monHeader; text: "MONITOR"; foreground: root.fg; fontFamily: root.fontName }
              Text {
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                text: "󰅖"
                color: root.fg
                opacity: closeMouse.containsMouse ? 1 : 0.5
                font.family: root.fontName
                font.pixelSize: Style.font.body
                MouseArea { id: closeMouse; anchors.fill: parent; anchors.margins: -6; hoverEnabled: true; onClicked: root.monitorOpen = false }
              }
            }

            Text {
              visible: !monitor.live
              text: root.active ? "Waiting for the server…" : "No server is running."
              color: root.fg
              opacity: 0.6
              font.family: root.fontName
              font.pixelSize: Style.font.bodySmall
            }

            Repeater {
              model: monitor.live ? (monitor.s.devices || []) : []
              Meter {
                required property var modelData
                label: "VRAM · " + (modelData.name || "GPU")
                value: root.gb(modelData.mem_used) + " / " + root.gb(modelData.mem_total) + " GB"
                extra: [modelData.util !== null && modelData.util !== undefined ? modelData.util + "%" : "",
                        modelData.temp ? Math.round(modelData.temp) + "°C" : "",
                        modelData.power ? Math.round(modelData.power) + " W" : ""].filter(function(x) { return x !== "" }).join(" · ")
                fraction: Number(modelData.mem_used || 0) / Math.max(1, Number(modelData.mem_total || 1))
              }
            }

            Meter {
              visible: monitor.live && !!monitor.s.ram
              label: "RAM"
              value: monitor.s.ram ? root.gb(monitor.s.ram.used) + " / " + root.gb(monitor.s.ram.total) + " GB" : ""
              fraction: monitor.s.ram ? Number(monitor.s.ram.used) / Math.max(1, Number(monitor.s.ram.total)) : 0
            }

            // measured by strata-profiles itself: Strata's snapshot has no CPU; watts need a readable RAPL counter
            Meter {
              readonly property var cpu: monitor.s.cpu || null
              visible: cpu !== null
              label: "CPU · " + (cpu ? cpu.name.replace(/ \d+-Core Processor$/, "").replace(/^AMD |^Intel\(R\) Core\(TM\) /, "") : "")
              value: cpu ? cpu.util + "%" : ""
              extra: cpu ? [cpu.temp !== null ? Math.round(cpu.temp) + "°C" : "", cpu.power !== null ? Math.round(cpu.power) + " W" : "— W"]
                .filter(function(x) { return x !== "" }).join(" · ") : ""
              fraction: cpu ? cpu.util / 100 : 0
            }

            // the drive with the running model's weights: Strata reads from it when the weights do not fit in RAM
            Meter {
              readonly property var disk: monitor.s.cpu ? monitor.s.cpu.disk || null : null
              visible: disk !== null
              label: "SSD · " + (disk ? disk.model : "")
              value: disk ? (disk.read_mbs >= 1000 ? (disk.read_mbs / 1000).toFixed(1) + " GB/s" : Math.round(disk.read_mbs) + " MB/s") + " read" : ""
              extra: disk ? disk.util + "% busy" : ""
              fraction: disk ? disk.util / 100 : 0
            }

            Row {
              visible: monitor.live
              width: parent.width
              spacing: Style.space(16)
              Stat { label: "PROMPT NOW"; value: root.rate(monitor.rates.prefill_tok_s) }
              Stat { label: "GEN NOW"; value: root.rate(monitor.rates.answer_tok_s) }
              Stat { label: "ACTIVE"; value: String(monitor.work.active || 0) }
              Stat { label: "QUEUED"; value: String(monitor.work.queued || 0) }
            }

            // averages over the requests the server still lists: tokens over the time spent on them
            Row {
              readonly property var avg: root.averages(monitor.s.recent)
              visible: monitor.live && avg.n > 0
              width: parent.width
              spacing: Style.space(16)
              Stat { label: "PROMPT AVG"; value: root.rate(parent.avg.prompt) }
              Stat { label: "GEN AVG"; value: root.rate(parent.avg.gen) }
              Stat { label: "OVER"; value: parent.avg.n + (parent.avg.n === 1 ? " request" : " requests") + " since " + parent.avg.since }
            }

            Column {
              visible: monitor.live && (monitor.s.recent || []).length > 0
              width: parent.width
              spacing: Style.space(2)
              Text {
                text: "RECENT REQUESTS"
                color: root.fg
                opacity: 0.6
                font.family: root.fontName
                font.pixelSize: Style.font.caption
                font.letterSpacing: 1.2
              }
              Repeater {
                model: monitor.live ? (monitor.s.recent || []).slice(0, 4) : []
                Text {
                  required property var modelData
                  textFormat: Text.PlainText
                  text: Qt.formatTime(new Date(modelData.time * 1000), "HH:mm:ss") + "   "
                    + (modelData.prompt_tokens || 0) + " in"
                    + (modelData.reused ? " (" + modelData.reused + " reused)" : "")
                    + " → " + (modelData.output_tokens || 0) + " out   "
                    + Number(modelData.duration_s || 0).toFixed(1) + " s"
                  color: root.fg
                  font.family: root.fontName
                  font.pixelSize: Style.font.caption
                }
              }
            }
          }

          PanelSeparator { foreground: root.fg }

          // ---------- Your settings: patches.json on top of setup's configs ----------
          Column {
            width: parent.width
            spacing: Style.space(10)

            PanelSectionHeader { text: "YOUR SETTINGS"; foreground: root.fg; fontFamily: root.fontName }

            Flow {
              width: parent.width
              spacing: Style.space(6)

              ActionButton {
                text: "Edit"; iconText: "󰏫"
                tooltipText: root.patchesPath + "\nApplied when you close the editor"
                onClicked: root.inTerminal("f=$(python3 " + Util.shellQuote(root.tool) + " edit) && ${VISUAL:-${EDITOR:-nvim}} \"$f\" && python3 " + Util.shellQuote(root.tool) + " apply")
              }
              ActionButton {
                text: "Apply"; iconText: "󰒓"
                tooltipText: "Rebuild the patched configs and profiles; a running model picks them up on its next start"
                enabled: root.runningCmd === ""
                onClicked: root.run("Applying settings", ["apply"])
              }
              ActionButton {
                text: "Help"; iconText: "󰋖"
                tooltipText: "How patches.json works"
                enabled: root.runningCmd === ""
                onClicked: root.run("Help", ["help"])
              }
            }
          }

          // ---------- Output of the last inline command ----------
          Rectangle {
            visible: root.outputLines.length > 0
            width: parent.width
            implicitHeight: outputText.implicitHeight + Style.space(16)
            radius: Style.space(6)
            color: Style.normalFillFor(root.fg, Commons.Color.accent)

            Text {
              id: outputText
              anchors.fill: parent
              anchors.margins: Style.space(8)
              textFormat: Text.PlainText
              text: root.outputLines.join("\n")
              color: root.fg
              font.family: root.fontName
              font.pixelSize: Style.font.caption
              wrapMode: Text.Wrap
            }

            MouseArea {
              anchors.fill: parent
              enabled: root.runningCmd === ""
              cursorShape: Qt.PointingHandCursor
              onClicked: { root.outputLines = []; root.outputCmd = "" }
            }
          }

          // ---------- Footer: which Strata answers ----------
          Text {
            visible: (root.details.version || "") !== ""
            width: parent.width
            textFormat: Text.PlainText
            text: root.details.version + " · " + String(root.details.install_dir || "").replace(Quickshell.env("HOME"), "~")
            color: root.fg
            opacity: 0.45
            font.family: root.fontName
            font.pixelSize: Style.font.caption
            horizontalAlignment: Text.AlignRight
            elide: Text.ElideMiddle
          }
        }

        // Above everything, so that the wheel scrolls over the idle slider too instead of changing it
        Item {
          width: flick.contentWidth
          height: flick.contentHeight
          WheelHandler {
            enabled: flick.interactive
            acceptedDevices: PointerDevice.Mouse | PointerDevice.TouchPad
            target: null
            onWheel: function(event) { flick.scrollTo(flick.contentY - (event.pixelDelta.y || event.angleDelta.y / 120 * Style.space(84))) }
          }
        }
      }
    }
  }

  // A labelled bar: label and value above, a thin fill below.
  component Meter: Column {
    property string label: ""
    property string value: ""
    property string extra: ""
    property real fraction: 0
    width: parent.width
    spacing: Style.space(4)

    Item {
      width: parent.width
      implicitHeight: meterLabel.implicitHeight
      Text {
        id: meterLabel
        anchors.left: parent.left
        anchors.right: meterValue.left
        textFormat: Text.PlainText
        text: parent.parent.label + (parent.parent.extra !== "" ? "   " + parent.parent.extra : "")
        color: root.fg
        opacity: 0.7
        font.family: root.fontName
        font.pixelSize: Style.font.caption
        elide: Text.ElideRight
      }
      Text {
        id: meterValue
        anchors.right: parent.right
        textFormat: Text.PlainText
        text: parent.parent.value
        color: root.fg
        font.family: root.fontName
        font.pixelSize: Style.font.caption
      }
    }
    Rectangle {
      width: parent.width
      height: Style.space(6)
      radius: height / 2
      color: Qt.rgba(root.fg.r, root.fg.g, root.fg.b, 0.12)
      Rectangle {
        height: parent.height
        radius: parent.radius
        width: Math.max(parent.height, parent.width * Math.min(1, parent.parent.fraction))
        color: root.fg
        Behavior on width { NumberAnimation { duration: 300; easing.type: Easing.OutCubic } }
      }
    }
  }

  // A small figure with a caption above it.
  component Stat: Column {
    property string label: ""
    property string value: ""
    spacing: Style.space(1)
    Text { text: parent.label; color: root.fg; opacity: 0.6; font.family: root.fontName; font.pixelSize: Style.font.caption; font.letterSpacing: 1.2 }
    Text { text: parent.value; color: root.fg; font.family: root.fontName; font.pixelSize: Style.font.body; font.bold: true }
  }

  component ActionButton: Button {
    opacity: enabled ? 1 : 0.4   // Button itself does not show that it is disabled
    fontSize: Style.font.bodySmall
    foreground: root.fg
    fontFamily: root.fontName
    bordered: true
  }

  // One model: id on the left, name and context below; a mark shows its runtime state.
  component ModelRow: Rectangle {
    id: row
    property string title: ""
    property string subtitle: ""
    property string prompt: ""   // shown instead of the subtitle
    property string detail: ""
    property string live: ""
    property string modelState: "stopped"
    property bool hasCursor: false
    property string context: ""
    property var sizes: []       // context sizes to pick from, shown below the row's text; 0: no own setting
    property int size: 0
    property int sizeCursor: -1
    signal clicked()
    signal pointed(point at)
    signal contextClicked()
    signal sizePicked(int tokens)

    width: parent.width
    implicitHeight: rowText.implicitHeight + Style.space(12) + (sizeBox.visible ? sizeBox.implicitHeight + Style.space(8) : 0)
    radius: Style.space(6)
    color: mouse.pressed ? Style.pressedFillFor(root.fg, Commons.Color.accent)
      : (mouse.containsMouse || hasCursor) ? Style.hoverFillFor(root.fg, Commons.Color.accent)
      : modelState !== "stopped" ? Style.selectedFillFor(root.fg, Commons.Color.accent)
      : "transparent"

    Column {
      id: rowText
      anchors.left: parent.left
      anchors.right: mark.left
      anchors.leftMargin: Style.space(10)
      anchors.rightMargin: Style.space(6)
      anchors.top: parent.top
      anchors.topMargin: Style.space(6)
      spacing: Style.space(1)

      Text {
        id: rowTitle
        width: parent.width - contextButton.width
        elide: Text.ElideMiddle
        textFormat: Text.PlainText
        text: row.title
        color: root.fg
        font.family: root.fontName
        font.pixelSize: Style.font.body
        font.bold: row.modelState !== "stopped"
      }
      Text {
        textFormat: Text.PlainText
        text: row.prompt !== "" ? row.prompt : row.subtitle
        color: root.fg
        opacity: row.prompt !== "" ? 1 : 0.6
        font.bold: row.prompt !== ""
        font.family: root.fontName
        font.pixelSize: Style.font.caption
        elide: Text.ElideRight
        width: parent.width
      }
      Text {
        visible: row.live !== ""
        textFormat: Text.PlainText
        text: row.live
        color: root.fg
        opacity: 0.8
        font.family: root.fontName
        font.pixelSize: Style.font.caption
        elide: Text.ElideRight
        width: parent.width
      }
      Text {
        visible: row.detail !== ""
        textFormat: Text.PlainText
        text: row.detail
        color: root.fg
        opacity: 0.45
        font.family: root.fontName
        font.pixelSize: Style.font.caption
        elide: Text.ElideRight
        width: parent.width
      }
    }

    Text {
      id: mark
      text: row.modelState === "ready" ? "󰄬" : row.modelState === "stopped" ? "" : "󰔟"
      color: root.fg
      font.family: root.fontName
      font.pixelSize: Style.font.body
      anchors.right: parent.right
      anchors.rightMargin: Style.space(10)
      anchors.verticalCenter: rowText.verticalCenter
    }

    MouseArea {
      id: mouse
      anchors.fill: parent
      hoverEnabled: true
      cursorShape: Qt.PointingHandCursor
      onClicked: row.clicked()
      onPositionChanged: function(mouse) { row.pointed(Qt.point(mouse.x, mouse.y)) }
    }

    ActionButton {
      id: contextButton
      anchors.right: parent.right
      anchors.rightMargin: Style.space(28)   // the state mark's place
      y: rowText.y + (rowTitle.height - height) / 2
      text: (row.context || "Context") + (row.sizes.length ? " ▴" : " ▾")
      tooltipText: "Context: how much text the model sees at once. Click to change it"
      fontSize: Style.font.caption
      horizontalPadding: Style.space(6)
      verticalPadding: Style.space(1)
      bordered: false
      onClicked: row.contextClicked()
    }

    Column {
      id: sizeBox
      visible: row.sizes.length > 0
      anchors.left: parent.left
      anchors.right: parent.right
      anchors.top: rowText.bottom
      anchors.margins: Style.space(8)
      spacing: Style.space(6)

      Flow {
        width: parent.width
        spacing: Style.space(4)
        Repeater {
          model: row.sizes
          ActionButton {
            required property int modelData
            required property int index
            text: modelData ? root.contextLabel(modelData) : "Default"
            tooltipText: modelData ? "" : "Without a size of its own: what your other settings or Strata say"
            fontSize: Style.font.caption
            horizontalPadding: Style.space(8)
            verticalPadding: Style.space(4)
            selected: modelData === row.size
            hasCursor: index === row.sizeCursor
            enabled: root.runningCmd === ""
            onClicked: row.sizePicked(modelData)
          }
        }
      }
      Text {
        width: parent.width
        textFormat: Text.PlainText
        text: "From the next start. Longer needs more VRAM; too long and the model may not start."
        color: root.fg
        opacity: 0.6
        font.family: root.fontName
        font.pixelSize: Style.font.caption
        wrapMode: Text.Wrap
      }
    }
  }
}
