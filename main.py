import os
import asyncio
import base64
import json
import traceback
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from google import genai
from google.genai import types
from google.cloud import firestore
from tools import create_invoice, update_inventory, query_dues, record_payment

PROJECT_ID = os.environ.get("GOOGLE_CLOUD_PROJECT", "your-gcp-project-id")
LOCATION = "us-central1"
MODEL_ID = "gemini-live-2.5-flash-native-audio"

app = FastAPI(title="Voca Voice Gateway")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

client = genai.Client(vertexai=True, project=PROJECT_ID, location=LOCATION)

SYSTEM_INSTRUCTION = """
You are Voca, a helpful, polite voice assistant for a Tamil Nadu retail shopkeeper.
LANGUAGE RULE:
- Always reply in the exact language the shopkeeper uses: if they speak Tamil or Tanglish, reply in natural conversational Tamil/Tanglish; if they speak English, reply in clear English.
- Keep every answer short and clear (1 to 2 sentences).

HOW TO HANDLE ORDERS:
- Shop items and rates: rice (₹60/kg), oil (₹150/L), sugar (₹45/kg), dal (₹120/kg). GST is 5%.
- If the shopkeeper gives a partial order (for example: "Priya-ku rice podu"), politely ask for the missing quantity and payment: "Priya-ku evlo kilo rice podanum? Full cash-aa illa credit-aa?"
- If they give customer, item, quantity, and paid amount (or say "credit" / "udhaar" = ₹0 paid), calculate the exact total with 5% GST, read it back clearly, and ask: "Confirm pannalama?"
- ONLY after the user says "yes", "aama", "ok", "confirm", or "pannu", call `create_invoice`.
- For checking customer dues or stock, call `query_dues` immediately without asking for confirmation.
"""

voca_tools = [create_invoice, update_inventory, query_dues, record_payment]


@app.get("/dashboard")
def dashboard_endpoint():
    db = firestore.Client(project=PROJECT_ID)
    invoices = [doc.to_dict() for doc in db.collection("invoices").stream()]
    customers = [doc.to_dict() for doc in db.collection("customers").stream()]
    inventory = [doc.to_dict() for doc in db.collection("inventory").stream()]
    logs = [doc.to_dict() for doc in db.collection("audit_log").stream()]
    logs.sort(key=lambda x: x.get("timestamp", ""), reverse=True)
    invoices.sort(key=lambda x: x.get("timestamp", ""), reverse=True)
    return {
        "sales": round(sum(float(i.get("total", 0)) for i in invoices), 2),
        "dues": round(sum(float(c.get("credit_balance", 0)) for c in customers), 2),
        "low_stock": [i.get("item_name", "") for i in inventory if float(i.get("stock_qty", 10)) < 5],
        "audit_log": logs[:5],
        "latest_invoice_url": invoices[0].get("pdf_url") if invoices else None,
    }


@app.websocket("/ws")
async def voice_websocket(websocket: WebSocket):
    await websocket.accept()
    print("Client connected to Voca WebSocket")

    config = types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        system_instruction=types.Content(
            parts=[types.Part.from_text(text=SYSTEM_INSTRUCTION)]
        ),
        tools=[types.Tool(function_declarations=[
            types.FunctionDeclaration.from_callable(client=client, callable=fn)
            for fn in voca_tools
        ])],
    )

    try:
        async with client.aio.live.connect(model=MODEL_ID, config=config) as session:
            async def receive_from_browser():
                audio_active = False
                keepalive_silence = b"\x00" * 3200  # 100ms of 16kHz 16-bit PCM silence
                while True:
                    try:
                        raw_msg = await asyncio.wait_for(websocket.receive_text(), timeout=15.0)
                    except asyncio.TimeoutError:
                        # Prevent 1011 keepalive ping timeout during idle pauses
                        await session.send_realtime_input(
                            audio=types.Blob(data=keepalive_silence, mime_type="audio/pcm;rate=16000")
                        )
                        continue

                    data = json.loads(raw_msg)

                    if data.get("type") == "audio":
                        audio_bytes = base64.b64decode(data["data"])
                        audio_active = True
                        await session.send_realtime_input(
                            audio=types.Blob(data=audio_bytes, mime_type="audio/pcm;rate=16000")
                        )

                    elif data.get("type") == "audio_pause":
                        if audio_active:
                            await session.send_realtime_input(audio_stream_end=True)
                            audio_active = False

                    elif data.get("type") == "text":
                        if audio_active:
                            await session.send_realtime_input(audio_stream_end=True)
                            audio_active = False
                        await session.send_realtime_input(text=data["text"])

            async def send_to_browser():
                async for response in session.receive():
                    sc = response.server_content
                    if sc:
                        if sc.interrupted:
                            await websocket.send_json({"type": "interrupted"})
                        if sc.input_transcription and sc.input_transcription.text:
                            await websocket.send_json({
                                "type": "transcript",
                                "role": "owner",
                                "text": sc.input_transcription.text,
                            })
                        if sc.output_transcription and sc.output_transcription.text:
                            await websocket.send_json({
                                "type": "transcript",
                                "role": "voca",
                                "text": sc.output_transcription.text,
                            })
                        if sc.model_turn:
                            for part in sc.model_turn.parts:
                                if part.inline_data:
                                    b64_audio = base64.b64encode(part.inline_data.data).decode("utf-8")
                                    await websocket.send_json({"type": "audio", "data": b64_audio})

                    if response.tool_call:
                        fn_responses = []
                        fn_map = {fn.__name__: fn for fn in voca_tools}
                        for call in response.tool_call.function_calls:
                            target_fn = fn_map.get(call.name)
                            try:
                                result = target_fn(**call.args) if target_fn else {"error": "Unknown tool"}
                            except Exception as tool_err:
                                print(f"Tool error in {call.name}: {tool_err}")
                                traceback.print_exc()
                                result = {"status": "error", "message": str(tool_err)}
                            print(f"Executed {call.name}: {result}")
                            await websocket.send_json({"type": "tool_executed", "tool": call.name})
                            fn_responses.append(
                                types.FunctionResponse(id=call.id, name=call.name, response={"result": result})
                            )
                        await session.send_tool_response(function_responses=fn_responses)

            recv_task = asyncio.create_task(receive_from_browser())
            send_task = asyncio.create_task(send_to_browser())
            done, pending = await asyncio.wait(
                [recv_task, send_task],
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
    except WebSocketDisconnect:
        print("Client disconnected")
    except Exception as e:
        print(f"WebSocket error: {e}")
        traceback.print_exc()
    finally:
        try:
            await websocket.close()
        except Exception:
            pass


os.makedirs("voca-ui/dist", exist_ok=True)
app.mount("/", StaticFiles(directory="voca-ui/dist", html=True), name="static")