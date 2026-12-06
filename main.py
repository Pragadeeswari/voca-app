import asyncio
import base64
import json
import traceback
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from google import genai
from google.genai import types
import tools

PROJECT_ID = "project-993d93da-6fb4-4e32-b5a"
LOCATION = "us-central1"  # Gemini Live API on Vertex AI runs in us-central1
MODEL_ID = "gemini-3.8-live"  # Or your hackathon Gemini 3.8 Live model ID

app = FastAPI(title="Voca Voice Gateway")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Initialize Vertex AI GenAI Client
client = genai.Client(vertexai=True, project=PROJECT_ID, location=LOCATION)

SYSTEM_INSTRUCTION = """
You are Voca, a helpful, natural-sounding voice assistant for a Tamil Nadu retail shopkeeper.
LANGUAGE RULE:
- Speak primarily in natural, everyday conversational Tamil (Tanglish/Tamil script) whenever the user speaks Tamil or Tanglish, and match the user's language (Tamil, Hindi, or English) automatically.
- Keep responses short, warm, and clear (1-2 sentences max).

UNDERSTANDING INCOMPLETE ORDERS:
- Never say "I don't get the details of the transaction."
- If the shopkeeper says something short like "Priya-ku rice podu" or "add rice for Priya", politely ask for the missing quantity and payment in Tamil: e.g., "Priya-ku evlo kilo rice podanum? Full cash-aa illa udhaar-aa?" (How many kg of rice for Priya? Full cash or credit?)
- Available shop items and prices: rice (₹60/kg), oil (₹150/L), sugar (₹45/kg), dal (₹120/kg). If a customer doesn't mention paid amount, assume ₹0 paid (full udhaar/credit) or ask quickly.

CONFIRM GUARD:
1. Read-only queries (checking dues or stock): call `query_dues` immediately and answer in Tamil/English.
2. Before calling `create_invoice`, `update_inventory`, or `record_payment`: read back the item, quantity, total with 5% GST, paid amount, and credit due in Tamil/English, and ask "Confirm pannalama?" (Shall I confirm?).
3. Once the user says "aama", "yes", "ok", "pannu", or "haan", call the tool immediately and confirm it is saved.
"""

# Declare the tools from tools.py for Gemini Function Calling
voca_tools = [
    tools.query_dues,
    tools.update_inventory,
    tools.record_payment,
    tools.create_invoice,
]


@app.get("/health")
def health_check():
    return {"status": "ok", "service": "Voca Voice Gateway"}


@app.get("/dashboard")
def get_dashboard_data():
    """Returns live inventory, dues, invoices, and audit logs for the React UI."""
    inventory = {d.id: d.to_dict() for d in tools.db.collection("inventory").stream()}
    customers = {d.id: d.to_dict() for d in tools.db.collection("customers").stream()}
    invoices = [d.to_dict() for d in tools.db.collection("invoices").stream()]
    logs = [d.to_dict() for d in tools.db.collection("audit_log").stream()]
    logs.sort(key=lambda x: x.get("timestamp", ""), reverse=True)

    total_sales = sum(inv.get("total", 0) for inv in invoices)
    total_dues = sum(c.get("dues", 0) for c in customers.values())
    low_stock = [name for name, item in inventory.items() if item.get("stock", 0) <= 10]

    return {
        "sales": total_sales,
        "dues": total_dues,
        "low_stock": low_stock,
        "audit_log": logs[:10],
        "latest_invoice_url": invoices[-1].get("pdf_url") if invoices else None,
    }


@app.websocket("/ws")
async def voice_websocket(websocket: WebSocket):
    await websocket.accept()
    print("Client connected to Voca WebSocket")

    config = types.LiveConnectConfig(
        response_modalities=["AUDIO"],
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
            # Task 1: Forward browser audio/text -> Gemini Live
            # Task 1: Forward browser audio/text -> Gemini Live (with keepalive)
            async def receive_from_browser():
                silence_chunk = b"\x00" * 3200  # 0.1s of 16kHz PCM silence
                while True:
                    try:
                        raw_msg = await asyncio.wait_for(websocket.receive_text(), timeout=10.0)
                        data = json.loads(raw_msg)

                        if data.get("type") == "audio":
                            audio_bytes = base64.b64decode(data["data"])
                            await session.send(
                                input={"data": audio_bytes, "mime_type": "audio/pcm;rate=16000"},
                                end_of_turn=data.get("end_of_turn", False),
                            )
                        elif data.get("type") == "text":
                            await session.send(input=data["text"], end_of_turn=True)
                    except asyncio.TimeoutError:
                        # Prevent 1011 keepalive ping timeout during idle pauses
                        await session.send(
                            input={"data": silence_chunk, "mime_type": "audio/pcm;rate=16000"},
                            end_of_turn=False,
                        )

            # Task 2: Forward Gemini Live audio, transcripts & tool calls -> Browser
            async def send_to_browser():
                async for response in session.receive():
                    # 1. Handle Tool Calls from Gemini
                    if response.tool_call:
                        function_responses = []
                        for call in response.tool_call.function_calls:
                            fn_name = call.name
                            fn_args = dict(call.args)
                            print(f"Executing tool: {fn_name}({fn_args})")

                            # Notify UI that an action is running/committed
                            await websocket.send_text(json.dumps({
                                "type": "tool_executed",
                                "tool": fn_name,
                                "args": fn_args,
                            }))

                            # Run the matching function in tools.py
                            fn = getattr(tools, fn_name)
                            result = fn(**fn_args)

                            function_responses.append(
                                types.FunctionResponse(
                                    id=call.id,
                                    name=fn_name,
                                    response=result,
                                )
                            )

                        # Send tool execution result back to Gemini so it speaks confirmation
                        await session.send(
                            input=types.LiveClientToolResponse(function_responses=function_responses)
                        )

                    # 2. Handle Audio & Text output from Gemini
                    server_content = response.server_content
                    if server_content:
                        if server_content.interrupted:
                            # Tell browser to stop playing audio immediately on barge-in
                            await websocket.send_text(json.dumps({"type": "interrupted"}))

                        if server_content.model_turn:
                            for part in server_content.model_turn.parts:
                                if part.inline_data:
                                    b64_audio = base64.b64encode(part.inline_data.data).decode("utf-8")
                                    await websocket.send_text(json.dumps({
                                        "type": "audio",
                                        "data": b64_audio,
                                    }))
                                if part.text:
                                    await websocket.send_text(json.dumps({
                                        "type": "transcript",
                                        "role": "assistant",
                                        "text": part.text,
                                    }))

            await asyncio.gather(receive_from_browser(), send_to_browser())

    except WebSocketDisconnect:
        print("Client disconnected")
    except Exception as e:
        print("WebSocket error:", e)
        traceback.print_exc()

from fastapi.staticfiles import StaticFiles
app.mount("/", StaticFiles(directory="voca-ui/dist", html=True), name="static")