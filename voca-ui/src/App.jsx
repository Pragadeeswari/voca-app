import { useState, useEffect, useRef } from "react";

const BACKEND_HTTP = window.location.hostname === "localhost" ? "http://127.0.0.1:8000" : "";
const BACKEND_WS = window.location.hostname === "localhost"
  ? "ws://127.0.0.1:8000/ws"
  : `${window.location.protocol === "https:" ? "wss:" : "ws:"}//${window.location.host}/ws`;

export default function App() {
  const [connected, setConnected] = useState(false);
  const [listening, setListening] = useState(false);
  const [transcripts, setTranscripts] = useState([]);
  const [textInput, setTextInput] = useState("");
  const [dashboard, setDashboard] = useState({
    sales: 0,
    dues: 0,
    low_stock: [],
    audit_log: [],
    latest_invoice_url: null,
  });

  const wsRef = useRef(null);
  const audioCtxRef = useRef(null);
  const micCtxRef = useRef(null);
  const processorRef = useRef(null);
  const streamRef = useRef(null);
  const nextPlayTimeRef = useRef(0);

  // Fetch live Today Dashboard stats from FastAPI -> Firestore
  const fetchDashboard = async () => {
    try {
      const res = await fetch(`${BACKEND_HTTP}/dashboard`);
      const data = await res.json();
      setDashboard(data);
    } catch (err) {
      console.error("Dashboard fetch failed:", err);
    }
  };

  useEffect(() => {
    fetchDashboard();
    const timer = setInterval(fetchDashboard, 4000);
    return () => clearInterval(timer);
  }, []);

  // Play incoming 24kHz PCM audio chunks from Gemini Live
  const playPcmAudio = (base64Data) => {
    if (!audioCtxRef.current) {
      audioCtxRef.current = new (window.AudioContext || window.webkitAudioContext)({
        sampleRate: 24000,
      });
    }
    const ctx = audioCtxRef.current;
    const binary = atob(base64Data);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);

    const int16 = new Int16Array(bytes.buffer);
    const float32 = new Float32Array(int16.length);
    for (let i = 0; i < int16.length; i++) float32[i] = int16[i] / 32768.0;

    const buffer = ctx.createBuffer(1, float32.length, 24000);
    buffer.getChannelData(0).set(float32);

    const source = ctx.createBufferSource();
    source.buffer = buffer;
    source.connect(ctx.destination);

    const startTime = Math.max(ctx.currentTime, nextPlayTimeRef.current);
    source.start(startTime);
    nextPlayTimeRef.current = startTime + buffer.duration;
  };

  // Connect WebSocket + Start Microphone Streaming (downsampled cleanly to 16kHz PCM)
  const startVoiceSession = async () => {
    setTranscripts([]);
    const ws = new WebSocket(BACKEND_WS);
    wsRef.current = ws;

    ws.onopen = async () => {
      setConnected(true);
      setListening(true);

      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      streamRef.current = stream;

      const micCtx = new (window.AudioContext || window.webkitAudioContext)();
      micCtxRef.current = micCtx;
      const source = micCtx.createMediaStreamSource(stream);
      const processor = micCtx.createScriptProcessor(4096, 1, 1);
      processorRef.current = processor;

      processor.onaudioprocess = (e) => {
        if (ws.readyState !== WebSocket.OPEN) return;
        const input = e.inputBuffer.getChannelData(0);
        const ratio = micCtx.sampleRate / 16000;
        const outLen = Math.floor(input.length / ratio);
        const int16 = new Int16Array(outLen);
        for (let i = 0; i < outLen; i++) {
          const sample = input[Math.floor(i * ratio)];
          int16[i] = Math.max(-1, Math.min(1, sample)) * 32767;
        }
        const b64 = btoa(String.fromCharCode(...new Uint8Array(int16.buffer)));
        ws.send(JSON.stringify({ type: "audio", data: b64 }));
      };

      source.connect(processor);
      processor.connect(micCtx.destination);
    };

    ws.onmessage = (event) => {
      const msg = JSON.parse(event.data);
      if (msg.type === "audio") {
        playPcmAudio(msg.data);
      } else if (msg.type === "interrupted") {
        // Barge-in: reset queued audio playback immediately
        nextPlayTimeRef.current = 0;
      } else if (msg.type === "transcript") {
        setTranscripts((prev) => [...prev.slice(-5), { role: msg.role, text: msg.text }]);
      } else if (msg.type === "tool_executed") {
        fetchDashboard();
      }
    };

    ws.onclose = () => {
      setConnected(false);
      setListening(false);
    };
  };

  const stopVoiceSession = () => {
    if (processorRef.current) processorRef.current.disconnect();
    if (micCtxRef.current) micCtxRef.current.close();
    if (streamRef.current) streamRef.current.getTracks().forEach((t) => t.stop());
    if (wsRef.current) wsRef.current.close();
    nextPlayTimeRef.current = 0;
    setListening(false);
    setConnected(false);
  };

  const sendQuickCommand = (text) => {
    if (!text.trim()) return;
    setTranscripts((prev) => [...prev.slice(-5), { role: "owner", text }]);
    if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
      wsRef.current.send(JSON.stringify({ type: "text", text }));
    }
    setTextInput("");
  };

  return (
    <div style={{ maxWidth: 430, margin: "0 auto", fontFamily: "system-ui, sans-serif", background: "#f5f7fb", minHeight: "100vh", paddingBottom: 32 }}>
      {/* Header */}
      <div style={{ background: "#0b2545", color: "white", padding: "18px 20px", textAlign: "center", fontWeight: 700, fontSize: 18 }}>
        Voca · {listening ? "Listening..." : "Tap mic to start"}
      </div>

      {/* Live Conversation & Voice Controls */}
      <div style={{ padding: 16 }}>
        <div style={{ background: "white", borderRadius: 16, padding: 16, boxShadow: "0 2px 8px rgba(0,0,0,0.06)", marginBottom: 16 }}>
          <div style={{ minHeight: 90, maxHeight: 160, overflowY: "auto", marginBottom: 12 }}>
            {transcripts.length === 0 ? (
              <p style={{ color: "#64748b", fontSize: 14, textAlign: "center", marginTop: 28 }}>
                Try saying: <i>"Priya-ku 2 kilo rice, 1 oil, bill pannu. 100 rupees kudutthaanga."</i>
              </p>
            ) : (
              transcripts.map((t, idx) => (
                <div key={idx} style={{
                  background: t.role === "owner" ? "#e2e8f0" : "#1d63dc",
                  color: t.role === "owner" ? "#0f172a" : "white",
                  padding: "8px 12px", borderRadius: 12, marginBottom: 8, fontSize: 14
                }}>
                  {t.text}
                </div>
              ))
            )}
          </div>

          {/* Big Mic Button */}
          <div style={{ textAlign: "center", margin: "12px 0" }}>
            <button
              onClick={listening ? stopVoiceSession : startVoiceSession}
              style={{
                width: 68, height: 68, borderRadius: "50%", border: "none", cursor: "pointer",
                background: listening ? "#dc2626" : "#0b2545", color: "white", fontSize: 26,
                boxShadow: "0 4px 12px rgba(0,0,0,0.2)"
              }}
            >
              {listening ? "⏹" : "🎤"}
            </button>
            <div style={{ fontSize: 12, color: "#64748b", marginTop: 6 }}>
              {listening ? "Listening · interrupt anytime" : "Tap to talk"}
            </div>
          </div>

          {/* Quick Confirm / Test Bar */}
          {connected && (
            <div style={{ display: "flex", gap: 8, marginTop: 12 }}>
              <button onClick={() => sendQuickCommand("Aama, confirm pannu")} style={{ flex: 1, background: "#15803d", color: "white", border: "none", padding: "10px", borderRadius: 10, fontWeight: 600, cursor: "pointer" }}>
                Aama / Yes
              </button>
              <button onClick={() => sendQuickCommand("Vendaam, cancel")} style={{ flex: 1, background: "#475569", color: "white", border: "none", padding: "10px", borderRadius: 10, fontWeight: 600, cursor: "pointer" }}>
                Change
              </button>
            </div>
          )}

          <div style={{ display: "flex", gap: 6, marginTop: 10 }}>
            <input
              value={textInput}
              onChange={(e) => setTextInput(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && sendQuickCommand(textInput)}
              placeholder="Or type Tamil/English command..."
              style={{ flex: 1, padding: "8px 10px", borderRadius: 8, border: "1px solid #cbd5e1", fontSize: 13 }}
            />
            <button onClick={() => sendQuickCommand(textInput)} style={{ background: "#0b2545", color: "white", border: "none", borderRadius: 8, padding: "0 12px", cursor: "pointer" }}>
              Send
            </button>
          </div>
        </div>

        {/* Today Dashboard */}
        <div style={{ background: "white", borderRadius: 16, padding: 16, boxShadow: "0 2px 8px rgba(0,0,0,0.06)" }}>
          <div style={{ fontWeight: 700, fontSize: 16, marginBottom: 12, color: "#0b2545" }}>Today</div>
          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr", gap: 8, marginBottom: 16 }}>
            <div style={{ background: "#f1f5f9", padding: 10, borderRadius: 10, textAlign: "center" }}>
              <div style={{ fontSize: 12, color: "#64748b" }}>Sales</div>
              <div style={{ fontWeight: 700, fontSize: 16 }}>₹{dashboard.sales}</div>
            </div>
            <div style={{ background: "#f1f5f9", padding: 10, borderRadius: 10, textAlign: "center" }}>
              <div style={{ fontSize: 12, color: "#64748b" }}>Dues</div>
              <div style={{ fontWeight: 700, fontSize: 16 }}>₹{dashboard.dues}</div>
            </div>
            <div style={{ background: "#f1f5f9", padding: 10, borderRadius: 10, textAlign: "center" }}>
              <div style={{ fontSize: 12, color: "#64748b" }}>Low stock</div>
              <div style={{ fontWeight: 700, fontSize: 13 }}>{dashboard.low_stock.length ? dashboard.low_stock.join(", ") : "All OK"}</div>
            </div>
          </div>

          <div style={{ background: "#fdf2f2", padding: 12, borderRadius: 12, marginBottom: 12 }}>
            <div style={{ fontWeight: 600, fontSize: 13, marginBottom: 8 }}>Recent actions (audit log)</div>
            {dashboard.audit_log.map((log, i) => (
              <div key={i} style={{ fontSize: 12, color: "#334155", marginBottom: 4 }}>
                • {log.action}
              </div>
            ))}
          </div>

          {dashboard.latest_invoice_url && (
            <a
              href={dashboard.latest_invoice_url}
              target="_blank"
              rel="noreferrer"
              style={{
                display: "block", textAlign: "center", background: "#1d63dc", color: "white",
                padding: "12px", borderRadius: 12, textDecoration: "none", fontWeight: 600, fontSize: 14
              }}
            >
              Share / Open Latest Invoice PDF
            </a>
          )}
        </div>
      </div>
    </div>
  );
}