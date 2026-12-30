/**
 * VoxDesk One-Line Embeddable Voice Widget (`widget/embed.js`)
 *
 * Usage:
 *   <script
 *     src="https://your-voxdesk-host/widget/embed.js"
 *     data-public-key="vdpk_..."
 *     data-agent-id="agent_..."
 *     data-primary-color="#2563eb"
 *     data-position="bottom-right"
 *     data-title="Voice Widget"
 *     async
 *   ></script>
 *
 * CSP-safe: no `eval`, no `new Function`, no inline event attributes, and all
 * text is rendered via `textContent`.
 */
(function (global) {
  "use strict";

  if (global.VoxDeskWidget && global.VoxDeskWidget.__initialized) {
    return;
  }

  function findWidgetScript() {
    if (typeof document === "undefined") {
      return null;
    }
    if (
      document.currentScript &&
      (document.currentScript.hasAttribute("data-public-key") ||
        document.currentScript.hasAttribute("data-voxdesk-public-key"))
    ) {
      return document.currentScript;
    }
    return document.querySelector(
      "script[data-public-key], script[data-voxdesk-public-key]"
    );
  }

  function resolveApiBase(scriptEl) {
    if (!scriptEl) {
      return "";
    }
    var explicit =
      scriptEl.getAttribute("data-api-base") ||
      scriptEl.getAttribute("data-voxdesk-api-base");
    if (explicit) {
      return explicit.replace(/\/+$/, "");
    }
    var src = scriptEl.getAttribute("src") || "";
    try {
      var parsed = new URL(src, global.location ? global.location.href : "http://localhost");
      return parsed.origin;
    } catch (_err) {
      return "";
    }
  }

  function encodeVarint(value) {
    var bytes = [];
    var v = value >>> 0;
    while (v > 0x7f) {
      bytes.push((v & 0x7f) | 0x80);
      v = v >>> 7;
    }
    bytes.push(v & 0x7f);
    return new Uint8Array(bytes);
  }

  function decodeVarint(buf, offset) {
    var result = 0;
    var shift = 0;
    var pos = offset;
    while (pos < buf.length) {
      var b = buf[pos++];
      result |= (b & 0x7f) << shift;
      if ((b & 0x80) === 0) {
        return { value: result >>> 0, offset: pos };
      }
      shift += 7;
    }
    return { value: result >>> 0, offset: pos };
  }

  function concatBytes(arrays) {
    var total = 0;
    for (var i = 0; i < arrays.length; i++) {
      total += arrays[i].length;
    }
    var out = new Uint8Array(total);
    var offset = 0;
    for (var j = 0; j < arrays.length; j++) {
      out.set(arrays[j], offset);
      offset += arrays[j].length;
    }
    return out;
  }

  function encodePipecatAudioFrame(pcm16Bytes, sampleRate, numChannels) {
    // AudioRawFrame: field 3 = bytes audio, field 4 = uint32 sample_rate, field 5 = uint32 num_channels
    var field3Tag = new Uint8Array([0x1a]);
    var field3Len = encodeVarint(pcm16Bytes.length);
    var field4Tag = new Uint8Array([0x20]);
    var field4Val = encodeVarint(sampleRate || 16000);
    var field5Tag = new Uint8Array([0x28]);
    var field5Val = encodeVarint(numChannels || 1);
    var inner = concatBytes([
      field3Tag,
      field3Len,
      pcm16Bytes,
      field4Tag,
      field4Val,
      field5Tag,
      field5Val,
    ]);
    // Frame: field 2 = AudioRawFrame audio
    var outerTag = new Uint8Array([0x12]);
    var outerLen = encodeVarint(inner.length);
    return concatBytes([outerTag, outerLen, inner]);
  }

  function decodePipecatFrame(rawBytes) {
    var buf = rawBytes instanceof Uint8Array ? rawBytes : new Uint8Array(rawBytes);
    var pos = 0;
    var decoder = new TextDecoder("utf-8");
    while (pos < buf.length) {
      var tagInfo = decodeVarint(buf, pos);
      pos = tagInfo.offset;
      var fieldNo = tagInfo.value >>> 3;
      var wireType = tagInfo.value & 0x07;
      if (wireType !== 2) {
        break;
      }
      var lenInfo = decodeVarint(buf, pos);
      pos = lenInfo.offset;
      var sub = buf.subarray(pos, pos + lenInfo.value);
      pos += lenInfo.value;

      if (fieldNo === 2) {
        // AudioRawFrame
        var apos = 0;
        var audioBytes = new Uint8Array(0);
        var sampleRate = 16000;
        while (apos < sub.length) {
          var atag = decodeVarint(sub, apos);
          apos = atag.offset;
          var afno = atag.value >>> 3;
          var awt = atag.value & 0x07;
          if (awt === 2) {
            var alen = decodeVarint(sub, apos);
            apos = alen.offset;
            if (afno === 3) {
              audioBytes = sub.subarray(apos, apos + alen.value);
            }
            apos += alen.value;
          } else if (awt === 0) {
            var aval = decodeVarint(sub, apos);
            apos = aval.offset;
            if (afno === 4) {
              sampleRate = aval.value;
            }
          } else {
            break;
          }
        }
        return { kind: "audio", audio: audioBytes, sampleRate: sampleRate };
      }

      if (fieldNo === 3) {
        // TranscriptionFrame
        var tpos = 0;
        var text = "";
        var userId = "assistant";
        while (tpos < sub.length) {
          var ttag = decodeVarint(sub, tpos);
          tpos = ttag.offset;
          var tfno = ttag.value >>> 3;
          var twt = ttag.value & 0x07;
          if (twt === 2) {
            var tlen = decodeVarint(sub, tpos);
            tpos = tlen.offset;
            var strVal = decoder.decode(sub.subarray(tpos, tpos + tlen.value));
            if (tfno === 3) {
              text = strVal;
            } else if (tfno === 4) {
              userId = strVal;
            }
            tpos += tlen.value;
          } else if (twt === 0) {
            tpos = decodeVarint(sub, tpos).offset;
          } else {
            break;
          }
        }
        return { kind: "transcription", text: text, userId: userId };
      }

      if (fieldNo === 4) {
        // MessageFrame
        var mpos = 0;
        var dataStr = "";
        while (mpos < sub.length) {
          var mtag = decodeVarint(sub, mpos);
          mpos = mtag.offset;
          var mfno = mtag.value >>> 3;
          var mwt = mtag.value & 0x07;
          if (mwt === 2) {
            var mlen = decodeVarint(sub, mpos);
            mpos = mlen.offset;
            if (mfno === 1) {
              dataStr = decoder.decode(sub.subarray(mpos, mpos + mlen.value));
            }
            mpos += mlen.value;
          } else {
            break;
          }
        }
        try {
          return { kind: "message", message: JSON.parse(dataStr) };
        } catch (_e) {
          return { kind: "message", message: { raw: dataStr } };
        }
      }
    }
    return { kind: "unknown" };
  }

  // ---------------------------------------------------------------- audio ---
  //
  // A4: the widget used to open a microphone permission prompt and hand the
  // stream to nothing. These four functions are the missing middle: capture the
  // visitor's audio, turn it into the 16-bit mono PCM the media plane expects,
  // and play the agent's PCM back with a small jitter buffer so a burst of
  // frames does not click.

  /** 16 kHz mono 16-bit little-endian, the rate the media plane negotiates. */
  var MIC_SAMPLE_RATE = 16000;

  /** Linear-interpolation downsample. Good enough for speech, and it is the same
   *  arithmetic the browser already does in every other WebRTC client. */
  function downsampleTo16k(input, srcRate) {
    var target = MIC_SAMPLE_RATE;
    if (!srcRate || srcRate === target) {
      return input;
    }
    var ratio = srcRate / target;
    var outLength = Math.floor(input.length / ratio);
    var out = new Float32Array(outLength);
    for (var i = 0; i < outLength; i++) {
      var pos = i * ratio;
      var left = Math.floor(pos);
      var right = Math.min(left + 1, input.length - 1);
      var frac = pos - left;
      out[i] = input[left] * (1 - frac) + input[right] * frac;
    }
    return out;
  }

  /** Float samples in [-1, 1] to signed 16-bit PCM bytes (clamped, not wrapped). */
  function float32ToPcm16(samples) {
    var out = new Uint8Array(samples.length * 2);
    var view = new DataView(out.buffer);
    for (var i = 0; i < samples.length; i++) {
      var v = samples[i];
      v = v > 1 ? 1 : v < -1 ? -1 : v;
      var int16 = v < 0 ? Math.round(v * 0x8000) : Math.round(v * 0x7fff);
      view.setInt16(i * 2, int16, true);
    }
    return out;
  }

  /** Signed 16-bit PCM bytes back to float samples, for playback. */
  function pcm16ToFloat32(bytes) {
    var count = Math.floor(bytes.length / 2);
    var view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    var out = new Float32Array(count);
    for (var i = 0; i < count; i++) {
      out[i] = view.getInt16(i * 2, true) / 0x8000;
    }
    return out;
  }

  /** Play PCM chunks back to back on one AudioContext, scheduling ahead by
   *  `leadSeconds` so network jitter does not become an audible gap. */
  function createPcmPlayer(context, leadSeconds) {
    var playhead = 0;
    var lead = typeof leadSeconds === "number" ? leadSeconds : 0.05;
    return {
      push: function (samples, sampleRate) {
        if (!context || !samples || !samples.length) {
          return;
        }
        var rate = sampleRate || MIC_SAMPLE_RATE;
        var buffer = context.createBuffer(1, samples.length, rate);
        var channel = buffer.getChannelData(0);
        for (var i = 0; i < samples.length; i++) {
          channel[i] = samples[i];
        }
        var source = context.createBufferSource();
        source.buffer = buffer;
        source.connect(context.destination);
        var now = context.currentTime;
        var startAt = Math.max(now + lead, playhead);
        source.start(startAt);
        playhead = startAt + buffer.duration;
      },
      stop: function () {
        playhead = 0;
      },
    };
  }

  function createWidgetInstance(options) {
    var state = {
      publicKey: options.publicKey || "",
      agentId: options.agentId || "",
      apiBase: options.apiBase || "",
      primaryColor: options.primaryColor || "#2563eb",
      position: options.position || "bottom-right",
      title: options.title || "Voice Widget",
      subtitle: options.subtitle || "Start a live voice call",
      greeting: options.greeting || "Hello! Click Start Voice Call to speak with our AI agent.",
      open: false,
      callStatus: "idle",
      muted: false,
      callId: null,
      ws: null,
      mediaStream: null,
      audioContext: null,
      micSource: null,
      micNode: null,
      player: null,
      transcript: [],
      error: null,
    };

    var container = null;
    var panel = null;
    var statusBadge = null;
    var transcriptBox = null;
    var actionBtn = null;
    var muteBtn = null;

    function renderTranscript() {
      if (!transcriptBox) {
        return;
      }
      while (transcriptBox.firstChild) {
        transcriptBox.removeChild(transcriptBox.firstChild);
      }
      if (state.transcript.length === 0) {
        var emptyEl = document.createElement("div");
        emptyEl.style.color = "#64748b";
        emptyEl.style.fontSize = "13px";
        emptyEl.textContent = state.greeting;
        transcriptBox.appendChild(emptyEl);
        return;
      }
      for (var i = 0; i < state.transcript.length; i++) {
        var item = state.transcript[i];
        var bubble = document.createElement("div");
        bubble.style.marginBottom = "8px";
        bubble.style.padding = "8px 10px";
        bubble.style.borderRadius = "8px";
        bubble.style.fontSize = "13px";
        bubble.style.lineHeight = "1.4";
        if (item.role === "user") {
          bubble.style.backgroundColor = state.primaryColor;
          bubble.style.color = "#ffffff";
          bubble.style.alignSelf = "flex-end";
        } else {
          bubble.style.backgroundColor = "#f1f5f9";
          bubble.style.color = "#0f172a";
          bubble.style.alignSelf = "flex-start";
        }
        bubble.textContent = item.text;
        transcriptBox.appendChild(bubble);
      }
      transcriptBox.scrollTop = transcriptBox.scrollHeight;
    }

    function updateStatusUI() {
      if (statusBadge) {
        statusBadge.textContent = state.error
          ? "Error: " + state.error
          : "Status: " + state.callStatus;
      }
      if (actionBtn) {
        actionBtn.textContent =
          state.callStatus === "connected" || state.callStatus === "connecting"
            ? "End Call"
            : "Start Voice Call";
        actionBtn.style.backgroundColor =
          state.callStatus === "connected" || state.callStatus === "connecting"
            ? "#dc2626"
            : state.primaryColor;
      }
      if (muteBtn) {
        muteBtn.style.display = state.callStatus === "connected" ? "inline-block" : "none";
        muteBtn.textContent = state.muted ? "Unmute Mic" : "Mute Mic";
      }
    }

    async function requestMicrophonePermission() {
      if (!global.navigator || !global.navigator.mediaDevices || !global.navigator.mediaDevices.getUserMedia) {
        throw new Error("Microphone capture is not supported in this browser.");
      }
      return await global.navigator.mediaDevices.getUserMedia({
        audio: {
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
          channelCount: 1,
          sampleRate: 16000,
        },
        video: false,
      });
    }

    // A4: the two halves that were missing. `startAudioCapture` wires the
    // microphone into the socket, `playAgentAudio` wires the socket into the
    // speakers.
    function startAudioCapture(ws) {
      var Ctx = global.AudioContext || global.webkitAudioContext;
      if (!Ctx) {
        throw new Error("Audio playback is not supported in this browser.");
      }
      var context = state.audioContext || new Ctx();
      state.audioContext = context;
      state.player = createPcmPlayer(context, 0.06);
      state.micSource = context.createMediaStreamSource(state.mediaStream);
      // ScriptProcessor is deprecated but it is the only capture node that works
      // without shipping a separate worklet module URL; the embed is a single
      // async script, and CSP forbids inlining one.
      var node = context.createScriptProcessor(4096, 1, 1);
      node.onaudioprocess = function (event) {
        if (state.muted || !state.ws || state.ws.readyState !== 1) {
          return;
        }
        var input = event.inputBuffer.getChannelData(0);
        var resampled = downsampleTo16k(input, context.sampleRate);
        var pcm = float32ToPcm16(resampled);
        try {
          state.ws.send(encodePipecatAudioFrame(pcm, MIC_SAMPLE_RATE, 1));
        } catch (_e) {
          // A send on a socket that just closed is not a call failure; the
          // socket's own onclose handler decides what happens next.
        }
      };
      state.micSource.connect(node);
      // Chrome only pumps a ScriptProcessor that is connected to a destination.
      node.connect(context.destination);
      state.micNode = node;
      if (context.state === "suspended" && context.resume) {
        context.resume();
      }
    }

    function playAgentAudio(decoded) {
      if (!state.player || !decoded || !decoded.audio || !decoded.audio.length) {
        return;
      }
      state.player.push(pcm16ToFloat32(decoded.audio), decoded.sampleRate);
    }

    async function startCall() {
      if (state.callStatus === "connected" || state.callStatus === "connecting") {
        stopCall();
        return;
      }
      state.error = null;
      state.callStatus = "requesting_mic_permission";
      updateStatusUI();

      try {
        state.mediaStream = await requestMicrophonePermission();
        state.callStatus = "connecting";
        updateStatusUI();

        var response = await fetch(state.apiBase + "/api/public/web-calls", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-VoxDesk-Public-Key": state.publicKey,
          },
          body: JSON.stringify({
            public_key: state.publicKey,
            agent_id: state.agentId || undefined,
            transport: "websocket",
          }),
        });
        if (!response.ok) {
          var errBody = await response.json().catch(function () {
            return {};
          });
          var msg =
            (errBody.detail && errBody.detail.message) ||
            (errBody.error && errBody.error.message) ||
            "Unable to start web call (" + response.status + ")";
          throw new Error(msg);
        }

        var callData = await response.json();
        state.callId = callData.call_id;
        var wsUrl = callData.url || "/telephony/web/ws";
        if (wsUrl.indexOf("ws://") !== 0 && wsUrl.indexOf("wss://") !== 0) {
          var baseOrigin = state.apiBase || (global.location ? global.location.origin : "http://localhost:8000");
          wsUrl = baseOrigin.replace(/^http/, "ws") + wsUrl;
        }
        var sep = wsUrl.indexOf("?") === -1 ? "?" : "&";
        var fullWsUrl = wsUrl + sep + "token=" + encodeURIComponent(callData.access_token);

        var ws = new WebSocket(fullWsUrl);
        ws.binaryType = "arraybuffer";
        state.ws = ws;

        ws.onopen = function () {
          state.callStatus = "connected";
          try {
            startAudioCapture(ws);
          } catch (captureErr) {
            state.error = captureErr && captureErr.message ? captureErr.message : "Audio capture failed";
            updateStatusUI();
            return;
          }
          updateStatusUI();
        };

        ws.onmessage = function (event) {
          if (event.data instanceof ArrayBuffer) {
            var decoded = decodePipecatFrame(new Uint8Array(event.data));
            if (decoded.kind === "audio") {
              // The agent's voice, played as it arrives.
              playAgentAudio(decoded);
            } else if (decoded.kind === "transcription" && decoded.text) {
              state.transcript.push({
                role: decoded.userId === "user" ? "user" : "assistant",
                text: decoded.text,
              });
              renderTranscript();
            } else if (decoded.kind === "message" && decoded.message) {
              if (decoded.message.type === "transcript_update" && decoded.message.text) {
                state.transcript.push({
                  role: decoded.message.role || "assistant",
                  text: decoded.message.text,
                });
                renderTranscript();
              }
            }
          }
        };

        ws.onerror = function () {
          state.error = "WebSocket connection error";
          state.callStatus = "error";
          updateStatusUI();
        };

        ws.onclose = function () {
          if (state.callStatus !== "error") {
            state.callStatus = "ended";
          }
          cleanupMedia();
          updateStatusUI();
        };
      } catch (err) {
        state.error = err && err.message ? err.message : "Call failed";
        state.callStatus = "error";
        cleanupMedia();
        updateStatusUI();
      }
    }

    function cleanupMedia() {
      if (state.micNode) {
        try {
          state.micNode.onaudioprocess = null;
          state.micNode.disconnect();
        } catch (_e) {}
        state.micNode = null;
      }
      if (state.micSource) {
        try {
          state.micSource.disconnect();
        } catch (_e) {}
        state.micSource = null;
      }
      if (state.player) {
        state.player.stop();
        state.player = null;
      }
      if (state.mediaStream) {
        var tracks = state.mediaStream.getTracks ? state.mediaStream.getTracks() : [];
        for (var i = 0; i < tracks.length; i++) {
          tracks[i].stop();
        }
        state.mediaStream = null;
      }
      if (state.audioContext && state.audioContext.close) {
        state.audioContext.close();
        state.audioContext = null;
      }
    }

    function stopCall() {
      if (state.ws) {
        try {
          state.ws.close(1000, "visitor_ended");
        } catch (_e) {}
        state.ws = null;
      }
      cleanupMedia();
      state.callStatus = "ended";
      updateStatusUI();
    }

    function toggleMute() {
      state.muted = !state.muted;
      if (state.mediaStream && state.mediaStream.getAudioTracks) {
        var tracks = state.mediaStream.getAudioTracks();
        for (var i = 0; i < tracks.length; i++) {
          tracks[i].enabled = !state.muted;
        }
      }
      updateStatusUI();
    }

    function mount() {
      if (typeof document === "undefined" || !document.body) {
        return;
      }
      container = document.createElement("div");
      container.setAttribute("data-voxdesk-widget-root", "true");
      container.style.position = "fixed";
      container.style.bottom = "20px";
      if (state.position === "bottom-left") {
        container.style.left = "20px";
      } else {
        container.style.right = "20px";
      }
      container.style.zIndex = "2147483000";
      container.style.fontFamily = "system-ui, -apple-system, sans-serif";

      panel = document.createElement("div");
      panel.style.display = "none";
      panel.style.width = "340px";
      panel.style.backgroundColor = "#ffffff";
      panel.style.borderRadius = "14px";
      panel.style.boxShadow = "0 12px 32px rgba(15, 23, 42, 0.18)";
      panel.style.border = "1px solid #e2e8f0";
      panel.style.marginBottom = "12px";
      panel.style.overflow = "hidden";

      var header = document.createElement("div");
      header.style.backgroundColor = state.primaryColor;
      header.style.color = "#ffffff";
      header.style.padding = "14px 16px";

      var titleEl = document.createElement("div");
      titleEl.style.fontWeight = "600";
      titleEl.style.fontSize = "15px";
      titleEl.textContent = state.title;
      header.appendChild(titleEl);

      var subEl = document.createElement("div");
      subEl.style.fontSize = "12px";
      subEl.style.opacity = "0.9";
      subEl.style.marginTop = "2px";
      subEl.textContent = state.subtitle;
      header.appendChild(subEl);

      statusBadge = document.createElement("div");
      statusBadge.style.padding = "8px 16px";
      statusBadge.style.fontSize = "12px";
      statusBadge.style.backgroundColor = "#f8fafc";
      statusBadge.style.borderBottom = "1px solid #e2e8f0";
      statusBadge.style.color = "#334155";
      statusBadge.textContent = "Status: idle";

      transcriptBox = document.createElement("div");
      transcriptBox.style.height = "210px";
      transcriptBox.style.overflowY = "auto";
      transcriptBox.style.padding = "12px 16px";
      transcriptBox.style.display = "flex";
      transcriptBox.style.flexDirection = "column";

      var controls = document.createElement("div");
      controls.style.padding = "12px 16px";
      controls.style.borderTop = "1px solid #e2e8f0";
      controls.style.display = "flex";
      controls.style.gap = "8px";

      actionBtn = document.createElement("button");
      actionBtn.type = "button";
      actionBtn.style.flex = "1";
      actionBtn.style.padding = "10px 14px";
      actionBtn.style.borderRadius = "8px";
      actionBtn.style.border = "none";
      actionBtn.style.color = "#ffffff";
      actionBtn.style.fontWeight = "600";
      actionBtn.style.cursor = "pointer";
      actionBtn.addEventListener("click", function () {
        startCall();
      });

      muteBtn = document.createElement("button");
      muteBtn.type = "button";
      muteBtn.style.padding = "10px 12px";
      muteBtn.style.borderRadius = "8px";
      muteBtn.style.border = "1px solid #cbd5e1";
      muteBtn.style.backgroundColor = "#ffffff";
      muteBtn.style.color = "#0f172a";
      muteBtn.style.cursor = "pointer";
      muteBtn.addEventListener("click", function () {
        toggleMute();
      });

      controls.appendChild(actionBtn);
      controls.appendChild(muteBtn);

      panel.appendChild(header);
      panel.appendChild(statusBadge);
      panel.appendChild(transcriptBox);
      panel.appendChild(controls);

      var launcher = document.createElement("button");
      launcher.type = "button";
      launcher.setAttribute("aria-label", "Open VoxDesk Voice Assistant");
      launcher.style.padding = "12px 18px";
      launcher.style.borderRadius = "9999px";
      launcher.style.border = "none";
      launcher.style.backgroundColor = state.primaryColor;
      launcher.style.color = "#ffffff";
      launcher.style.fontWeight = "600";
      launcher.style.fontSize = "14px";
      launcher.style.cursor = "pointer";
      launcher.style.boxShadow = "0 8px 20px rgba(15, 23, 42, 0.2)";
      launcher.textContent = state.title;
      launcher.addEventListener("click", function () {
        state.open = !state.open;
        panel.style.display = state.open ? "block" : "none";
      });

      container.appendChild(panel);
      container.appendChild(launcher);
      document.body.appendChild(container);

      renderTranscript();
      updateStatusUI();
    }

    return {
      state: state,
      mount: mount,
      startCall: startCall,
      stopCall: stopCall,
      toggleMute: toggleMute,
      encodePipecatAudioFrame: encodePipecatAudioFrame,
      decodePipecatFrame: decodePipecatFrame,
    };
  }

  var scriptEl = findWidgetScript();

  /**
   * The loader iframe, when the tenant used the hosted loader rather than the
   * bare script tag. It carries `data-product-name` / `data-primary` resolved
   * from the tenant's brand theme, which is the only way this script can know
   * the product's name without an API call of its own.
   */
  var frameEl =
    typeof document !== "undefined" && document.querySelector
      ? document.querySelector("iframe[data-voxdesk-widget]")
      : null;

  /**
   * `data-mode="voice" | "chat" | "both"`. An unknown value falls back to
   * `voice`, because a typo must not leave a customer with no widget at all.
   */
  function resolveMode(el) {
    var raw = el ? (el.getAttribute("data-mode") || "voice") : "voice";
    var value = String(raw).toLowerCase().trim();
    if (value === "chat" || value === "both" || value === "voice") {
      return value;
    }
    return "voice";
  }

  function resolveChatSrc(el) {
    var src = el && el.getAttribute("src") ? el.getAttribute("src") : "";
    if (!src) {
      return "";
    }
    var cut = src.lastIndexOf("/");
    return (cut >= 0 ? src.slice(0, cut + 1) : "") + "chat.js";
  }

  var mode = resolveMode(scriptEl);

  var defaultOptions = {
    publicKey: scriptEl
      ? scriptEl.getAttribute("data-public-key") ||
        scriptEl.getAttribute("data-voxdesk-public-key") ||
        ""
      : "",
    agentId: scriptEl
      ? scriptEl.getAttribute("data-agent-id") ||
        scriptEl.getAttribute("data-voxdesk-agent-id") ||
        ""
      : "",
    apiBase: resolveApiBase(scriptEl),
    // Precedence: an explicit data attribute on the snippet, then the theme the
    // loader resolved from the tenant's brand (stamped on the frame), then the
    // platform default. Without the middle step a white-labelled deployment
    // keeps the vendor's blue on every customer site.
    primaryColor:
      (scriptEl &&
        (scriptEl.getAttribute("data-primary-color") ||
          scriptEl.getAttribute("data-theme-color"))) ||
      (frameEl && frameEl.getAttribute("data-primary")) ||
      "#2563eb",
    position: scriptEl
      ? scriptEl.getAttribute("data-position") || "bottom-right"
      : "bottom-right",
    title:
      (scriptEl && scriptEl.getAttribute("data-title")) ||
      (frameEl && frameEl.getAttribute("data-product-name")) ||
      "Voice Widget",
    subtitle: scriptEl
      ? scriptEl.getAttribute("data-subtitle") ||
        "Start a live voice call"
      : "Start a live voice call",
    mode: mode,
    greeting: scriptEl
      ? scriptEl.getAttribute("data-greeting") ||
        "Hello! Click Start Voice Call to speak with our AI agent."
      : "Hello! Click Start Voice Call to speak with our AI agent.",
  };

  var instance = createWidgetInstance(defaultOptions);
  var wantsVoice = mode === "voice" || mode === "both";
  var wantsChat = mode === "chat" || mode === "both";

  function mountChat() {
    var target = document.getElementById("voxdesk-chat");
    if (!target) {
      // No container supplied: create one beside the voice launcher rather than
      // silently doing nothing, which reads as "the chat widget is broken".
      target = document.createElement("div");
      target.id = "voxdesk-chat";
      document.body.appendChild(target);
    }
    var chatSrc = resolveChatSrc(scriptEl);
    if (!chatSrc) {
      return;
    }
    var tag = document.createElement("script");
    tag.src = chatSrc;
    tag.async = true;
    tag.setAttribute("data-public-key", defaultOptions.publicKey);
    target.setAttribute("data-mount-ready", "1");
    document.head.appendChild(tag);
  }

  if (typeof document !== "undefined") {
    var start = function () {
      if (!defaultOptions.publicKey) {
        return;
      }
      if (wantsVoice) {
        instance.mount();
      }
      if (wantsChat) {
        mountChat();
      }
    };
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", start);
    } else {
      start();
    }
  }

  global.VoxDeskWidget = {
    __initialized: true,
    mode: mode,
    create: createWidgetInstance,
    instance: instance,
    encodePipecatAudioFrame: encodePipecatAudioFrame,
    decodePipecatFrame: decodePipecatFrame,
    // Exported so the audio arithmetic can be verified from a test runner that
    // has no browser: a resampler nobody can measure is a resampler nobody knows.
    downsampleTo16k: downsampleTo16k,
    float32ToPcm16: float32ToPcm16,
    pcm16ToFloat32: pcm16ToFloat32,
    createPcmPlayer: createPcmPlayer,
    MIC_SAMPLE_RATE: MIC_SAMPLE_RATE,
  };
})(typeof window !== "undefined" ? window : globalThis);
