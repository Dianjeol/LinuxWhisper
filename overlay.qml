import QtQuick
import Quickshell
import Quickshell.Io
import Quickshell.Wayland

ShellRoot {
    id: root
    property string mode: "idle"
    property bool active: false
    property bool closing: false
    property real targetLevel: 0
    property real smoothLevel: 0
    property real fadeAlpha: 0
    property real haloScale: 0.90
    property real elapsed: 0
    property real lastTickMs: 0
    property var history: {
        var arr = new Array(56)
        for (var i = 0; i < 56; i++) arr[i] = 0
        return arr
    }

    readonly property int overlaySize: 260
    readonly property real center: 130
    readonly property real discRadius: 112.0
    readonly property real baseRadius: 62.0
    readonly property real coreRadius: 30.0
    readonly property int barCount: 56
    readonly property real tau: Math.PI * 2
    readonly property real fadeInSec: 0.18
    readonly property real fadeOutSec: 0.16
    readonly property int glowSize: 100

    function resetHistory() {
        var arr = new Array(barCount)
        for (var i = 0; i < barCount; i++) arr[i] = 0
        history = arr
    }

    function begin(newMode) {
        mode = newMode
        if (!active) {
            resetHistory()
            smoothLevel = 0
            targetLevel = 0
            fadeAlpha = 0
            haloScale = 0.90
            elapsed = 0
        } else if (closing) {
            resetHistory()
            smoothLevel = 0
            targetLevel = 0
        }
        closing = false
        active = true
        lastTickMs = Date.now()
        levelTimeout.restart()
        frameTimer.start()
    }

    function end() {
        levelTimeout.stop()
        targetLevel = 0
        if (active) {
            closing = true
        }
    }

    Timer {
        id: levelTimeout
        interval: 1500
        onTriggered: {
            if (root.active && !root.closing) {
                root.closing = true
            }
        }
    }

    Timer {
        id: frameTimer
        interval: 20
        repeat: true
        running: false
        onTriggered: {
            var now = Date.now()
            var dt = Math.max(0.0, Math.min(0.1, (now - root.lastTickMs) / 1000.0))
            root.lastTickMs = now

            if (!root.active) {
                stop()
                return
            }

            root.elapsed += dt
            if (root.closing) {
                root.fadeAlpha -= dt / root.fadeOutSec
                if (root.fadeAlpha <= 0.0) {
                    root.fadeAlpha = 0.0
                    root.haloScale = 0.90
                    root.active = false
                    root.closing = false
                    root.mode = "idle"
                    stop()
                    return
                }
            } else {
                root.fadeAlpha = Math.min(1.0, root.fadeAlpha + dt / root.fadeInSec)
            }

            var tauLevel = root.targetLevel >= root.smoothLevel ? 0.05 : 0.20
            root.smoothLevel += (root.targetLevel - root.smoothLevel) * (1.0 - Math.exp(-dt / tauLevel))

            var nextHistory = root.history
            nextHistory.shift()
            nextHistory.push(root.smoothLevel)
            root.history = nextHistory

            var targetScale = 0.90 + 0.10 * root.fadeAlpha
            root.haloScale += (targetScale - root.haloScale) * (1.0 - Math.exp(-dt / 0.09))

            barsCanvas.requestPaint()
        }
    }

    Socket {
        path: Quickshell.env("LINUXWHISPER_OVERLAY_SOCKET")
        connected: true
        parser: SplitParser {
            onRead: data => {
                if (data.startsWith("level:")) {
                    if (root.active && !root.closing) {
                        var value = Number(data.slice(6))
                        if (!isNaN(value)) {
                            root.targetLevel = Math.max(0.0, Math.min(1.0, value))
                            levelTimeout.restart()
                        }
                    }
                } else if (data === "alt" || data === "f4") {
                    root.begin(data)
                } else {
                    root.end()
                }
            }
        }
        onConnectedChanged: if (!connected) {
            root.active = false
            root.closing = false
            root.mode = "idle"
            Qt.callLater(Qt.quit)
        }
        onError: {
            root.active = false
            root.closing = false
            root.mode = "idle"
            Qt.callLater(Qt.quit)
        }
    }

    PanelWindow {
        visible: root.active
        anchors.bottom: true
        margins.bottom: 26
        implicitWidth: root.overlaySize
        implicitHeight: root.overlaySize
        color: "transparent"
        WlrLayershell.namespace: "linuxwhisper-recording"
        WlrLayershell.layer: WlrLayer.Overlay
        WlrLayershell.keyboardFocus: WlrKeyboardFocus.None
        exclusionMode: ExclusionMode.Ignore
        mask: Region {}

        Item {
            id: halo
            width: root.overlaySize
            height: root.overlaySize
            opacity: root.fadeAlpha
            scale: root.haloScale
            transformOrigin: Item.Center

            Canvas {
                id: bgCanvas
                anchors.fill: parent
                renderTarget: Canvas.Image
                onPaint: {
                    var ctx = getContext("2d")
                    ctx.clearRect(0, 0, width, height)
                    var cx = root.center
                    var cy = root.center
                    var disc = root.discRadius
                    var base = root.baseRadius

                    var shadow = ctx.createRadialGradient(cx, cy, disc * 0.55, cx, cy, disc + 14)
                    shadow.addColorStop(0.0, "rgba(0, 0, 0, 0.42)")
                    shadow.addColorStop(0.80, "rgba(0, 0, 0, 0.34)")
                    shadow.addColorStop(1.0, "rgba(0, 0, 0, 0.0)")
                    ctx.fillStyle = shadow
                    ctx.beginPath()
                    ctx.arc(cx, cy, disc + 14, 0, root.tau)
                    ctx.fill()

                    var glass = ctx.createRadialGradient(cx, cy - 34, 6, cx, cy, disc)
                    glass.addColorStop(0.0, "rgba(33, 38, 48, 0.90)")
                    glass.addColorStop(0.62, "rgba(14, 17, 22, 0.86)")
                    glass.addColorStop(1.0, "rgba(5, 6, 8, 0.82)")
                    ctx.fillStyle = glass
                    ctx.beginPath()
                    ctx.arc(cx, cy, disc, 0, root.tau)
                    ctx.fill()

                    ctx.save()
                    ctx.beginPath()
                    ctx.arc(cx, cy, disc, 0, root.tau)
                    ctx.clip()
                    var shine = ctx.createLinearGradient(cx - 100, cy - 125, cx + 80, cy + 80)
                    shine.addColorStop(0.0, "rgba(255, 255, 255, 0.075)")
                    shine.addColorStop(0.55, "rgba(255, 255, 255, 0.012)")
                    shine.addColorStop(1.0, "rgba(255, 255, 255, 0.0)")
                    ctx.fillStyle = shine
                    ctx.fillRect(0, 0, width, height)
                    ctx.restore()

                    ctx.lineWidth = 1.0
                    ctx.strokeStyle = "rgba(255, 255, 255, 0.11)"
                    ctx.beginPath()
                    ctx.arc(cx, cy, disc - 0.75, 0, root.tau)
                    ctx.stroke()

                    ctx.lineWidth = 0.8
                    ctx.strokeStyle = "rgba(255, 255, 255, 0.05)"
                    ctx.beginPath()
                    ctx.arc(cx, cy, base - 5, 0, root.tau)
                    ctx.stroke()
                }
            }

            Canvas {
                id: barsCanvas
                anchors.fill: parent
                onPaint: {
                    var ctx = getContext("2d")
                    ctx.clearRect(0, 0, width, height)
                    var cx = root.center
                    var cy = root.center
                    var isEdit = root.mode === "f4"

                    // Rotating dashed inner guide ring
                    ctx.save()
                    ctx.lineWidth = 1.2
                    if (ctx.setLineDash) {
                        ctx.setLineDash([1.0, 6.5])
                        ctx.lineDashOffset = -root.elapsed * 9.0
                    }
                    ctx.strokeStyle = isEdit
                        ? "rgba(245, 178, 140, 0.24)"
                        : "rgba(140, 209, 245, 0.20)"
                    ctx.beginPath()
                    ctx.arc(cx, cy, 54.0, 0, root.tau)
                    ctx.stroke()
                    ctx.restore()

                    // 56 radial equalizer bars with rotating gradient
                    var barAlpha = 0.40 + 0.58 * Math.min(1.0, root.smoothLevel * 1.8)
                    var angleGrad = root.elapsed * 0.18
                    var dx = Math.cos(angleGrad) * root.discRadius
                    var dy = Math.sin(angleGrad) * root.discRadius
                    var grad = ctx.createLinearGradient(cx - dx, cy - dy, cx + dx, cy + dy)
                    if (isEdit) {
                        grad.addColorStop(0.0, "rgba(250, 204, 120, " + barAlpha.toFixed(3) + ")")
                        grad.addColorStop(0.34, "rgba(245, 152, 118, " + barAlpha.toFixed(3) + ")")
                        grad.addColorStop(0.67, "rgba(242, 110, 138, " + barAlpha.toFixed(3) + ")")
                        grad.addColorStop(1.0, "rgba(198, 122, 250, " + barAlpha.toFixed(3) + ")")
                    } else {
                        grad.addColorStop(0.0, "rgba(77, 237, 212, " + barAlpha.toFixed(3) + ")")
                        grad.addColorStop(0.34, "rgba(92, 168, 250, " + barAlpha.toFixed(3) + ")")
                        grad.addColorStop(0.67, "rgba(158, 122, 250, " + barAlpha.toFixed(3) + ")")
                        grad.addColorStop(1.0, "rgba(250, 107, 158, " + barAlpha.toFixed(3) + ")")
                    }

                    ctx.lineCap = "round"
                    ctx.lineWidth = 2.2
                    ctx.strokeStyle = grad
                    ctx.beginPath()
                    var hist = root.history
                    for (var i = 0; i < root.barCount; i++) {
                        var value = hist[root.barCount - 1 - i]
                        var len = 4.0 + 40.0 * Math.pow(value, 0.85)
                        var ang = -Math.PI / 2 + root.tau * i / root.barCount
                        var cosA = Math.cos(ang)
                        var sinA = Math.sin(ang)
                        ctx.moveTo(cx + cosA * root.baseRadius, cy + sinA * root.baseRadius)
                        ctx.lineTo(cx + cosA * (root.baseRadius + len), cy + sinA * (root.baseRadius + len))
                    }
                    ctx.stroke()
                }
            }

            Canvas {
                id: glowCanvas
                width: root.glowSize
                height: root.glowSize
                anchors.centerIn: parent
                opacity: 0.40 + 0.55 * Math.min(1.0, root.smoothLevel * 1.5)
                renderTarget: Canvas.Image
                property bool isEdit: root.mode === "f4"
                onIsEditChanged: requestPaint()
                onPaint: {
                    var ctx = getContext("2d")
                    ctx.clearRect(0, 0, width, height)
                    var c = root.glowSize / 2
                    var glow = ctx.createRadialGradient(c, c, root.coreRadius * 0.45, c, c, 50.0)
                    if (isEdit) {
                        glow.addColorStop(0.0, "rgba(248, 170, 120, 0.42)")
                        glow.addColorStop(0.55, "rgba(248, 170, 120, 0.07)")
                        glow.addColorStop(1.0, "rgba(248, 170, 120, 0.0)")
                    } else {
                        glow.addColorStop(0.0, "rgba(107, 224, 250, 0.42)")
                        glow.addColorStop(0.55, "rgba(107, 224, 250, 0.07)")
                        glow.addColorStop(1.0, "rgba(107, 224, 250, 0.0)")
                    }
                    ctx.fillStyle = glow
                    ctx.beginPath()
                    ctx.arc(c, c, 50.0, 0, root.tau)
                    ctx.fill()
                }
            }

            Canvas {
                id: coreCanvas
                width: root.glowSize
                height: root.glowSize
                anchors.centerIn: parent
                scale: (root.coreRadius + 2.0 * root.smoothLevel) / root.coreRadius
                transformOrigin: Item.Center
                renderTarget: Canvas.Image
                onPaint: {
                    var ctx = getContext("2d")
                    ctx.clearRect(0, 0, width, height)
                    var cx = root.glowSize / 2
                    var cy = root.glowSize / 2
                    var r = root.coreRadius

                    var body = ctx.createRadialGradient(cx, cy - 9, 3, cx, cy, r)
                    body.addColorStop(0.0, "rgba(41, 46, 56, 1.0)")
                    body.addColorStop(1.0, "rgba(11, 13, 17, 1.0)")
                    ctx.fillStyle = body
                    ctx.beginPath()
                    ctx.arc(cx, cy, r, 0, root.tau)
                    ctx.fill()

                    ctx.lineWidth = 1.0
                    ctx.strokeStyle = "rgba(255, 255, 255, 0.16)"
                    ctx.beginPath()
                    ctx.arc(cx, cy, r, 0, root.tau)
                    ctx.stroke()

                    // Microphone capsule icon
                    ctx.lineCap = "round"
                    ctx.lineJoin = "round"
                    ctx.lineWidth = 1.9
                    ctx.strokeStyle = "rgba(237, 245, 255, 0.94)"

                    var x = cx - 4.5
                    var y = cy - 15.0
                    var w = 9.0
                    var h = 20.0
                    var rad = 4.5
                    ctx.beginPath()
                    ctx.arc(x + w - rad, y + rad, rad, -Math.PI / 2, 0)
                    ctx.arc(x + w - rad, y + h - rad, rad, 0, Math.PI / 2)
                    ctx.arc(x + rad, y + h - rad, rad, Math.PI / 2, Math.PI)
                    ctx.arc(x + rad, y + rad, rad, Math.PI, 1.5 * Math.PI)
                    ctx.closePath()
                    ctx.stroke()

                    ctx.beginPath()
                    ctx.arc(cx, cy + 1.0, 10.0, 0, Math.PI)
                    ctx.stroke()

                    ctx.beginPath()
                    ctx.moveTo(cx, cy + 11.0)
                    ctx.lineTo(cx, cy + 17.0)
                    ctx.moveTo(cx - 5.0, cy + 17.0)
                    ctx.lineTo(cx + 5.0, cy + 17.0)
                    ctx.stroke()
                }
            }
        }
    }
}
