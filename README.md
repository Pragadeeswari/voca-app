# Voca — Multilingual Voice Assistant for Small Retail Shops

**Voca** is a real-time, voice-first retail counter assistant built for the **Build with Google Gemini Hackathon**. It helps small business owners manage inventory, generate 5% GST PDF bills, and track customer credit (*udhaar*) hands-free using natural speech in **Tamil, Tanglish, Hindi, and English**.

---

## Key Features

* **Real-Time Duplex Voice (`Gemini Live`):** Uses `gemini-live-2.5-flash-native-audio` on Vertex AI over WebSockets for low-latency speech-to-speech interaction without chaining separate STT, LLM, and TTS pipelines.
* **Multilingual Retail Understanding:** Automatically responds in the shopkeeper's spoken language (Tamil, Tanglish, Hindi, or English).
* **Deterministic Bookkeeping (`tools.py`):** Offloads all math, stock deductions, 5% GST calculations, credit balance updates, and PDF receipt generation to Python functions rather than relying on LLM arithmetic.
* **Confirm Guard Safety Rule:** Before modifying inventory or issuing an invoice, Voca reads back the calculated total with GST and waits for explicit voice or on-screen confirmation (*"Confirm pannalama?"*).
* **Cloud Ledger & Receipt Storage:** Persists live `inventory`, `customers`, `invoices`, and `audit_log` collections in **Cloud Firestore** and uploads shareable PDF receipts to **Cloud Storage** (`voca-invoices-buckets`).
* **Mobile-First Counter UI (`voca-ui`):** A React + Vite web interface featuring one-tap mic controls, live bidirectional transcripts, quick confirmation buttons, and a daily sales/dues dashboard.

---

## Architecture & Workflow

### System Architecture
<img width="940" height="529" alt="image" src="https://github.com/user-attachments/assets/c8d2ff09-8c54-4608-a94d-f6a3931d1a7a" />


### End-to-End Conversation & Billing Flowc
<img width="919" height="406" alt="image" src="https://github.com/user-attachments/assets/e874de43-f88d-4011-858b-0660626b4536" />



---

## Repository Structure

```text
voca-app/
├── main.py              # FastAPI server, /dashboard API, and /ws Gemini Live WebSocket bridge
├── tools.py             # Python tools for GST invoicing, stock updates, credit tracking & PDF generation
├── requirements.txt     # Backend Python dependencies
├── Dockerfile           # Single-container build recipe for Cloud Run
└── voca-ui/             # React + Vite frontend
    ├── src/App.jsx      # Audio capture/playback, WebSocket client & retail counter UI
    └── dist/            # Compiled static frontend served by FastAPI
