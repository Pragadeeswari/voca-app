import datetime
import os
from google.cloud import firestore
from google.cloud import storage
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

PROJECT_ID = os.environ.get("GOOGLE_CLOUD_PROJECT", "your-gcp-project-id")
BUCKET_NAME = "voca-invoices-buckets"

db = firestore.Client(project=PROJECT_ID)
storage_client = storage.Client(project=PROJECT_ID)


def log_audit(action_text: str):
    """Logs every committed action to Firestore for the live dashboard."""
    db.collection("audit_log").add({
        "action": action_text,
        "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat()
    })


def query_dues(customer_name: str) -> dict:
    """Checks pending credit balance for a customer (or all customers)."""
    if customer_name.lower() == "all":
        docs = db.collection("customers").stream()
        dues_list = {d.id: d.to_dict().get("dues", 0) for d in docs}
        return {"status": "success", "all_dues": dues_list}

    doc = db.collection("customers").document(customer_name.lower()).get()
    if not doc.exists:
        return {"status": "not_found", "message": f"No dues record found for {customer_name}."}
    return {"status": "success", "customer": customer_name, "dues": doc.to_dict().get("dues", 0)}


def update_inventory(item: str, qty_change: float) -> dict:
    """Adds or subtracts stock quantity in Firestore."""
    doc_ref = db.collection("inventory").document(item.lower())
    doc = doc_ref.get()
    if not doc.exists:
        return {"status": "error", "message": f"Item '{item}' not found in inventory."}

    current_stock = doc.to_dict().get("stock", 0)
    new_stock = current_stock + qty_change
    doc_ref.update({"stock": new_stock})

    log_audit(f"Stock: {item} {qty_change:+g} {doc.to_dict().get('unit', '')}")
    return {"status": "success", "item": item, "new_stock": new_stock}


def record_payment(customer: str, amount: float, mode: str = "cash") -> dict:
    """Reduces a customer's credit balance when they make a payment."""
    cust_ref = db.collection("customers").document(customer.lower())
    doc = cust_ref.get()
    current_dues = doc.to_dict().get("dues", 0) if doc.exists else 0
    new_dues = max(0, current_dues - amount)

    cust_ref.set({"name": customer, "dues": new_dues}, merge=True)
    log_audit(f"Payment ₹{amount:g} · {customer} ({mode})")
    return {"status": "success", "customer": customer, "paid": amount, "remaining_dues": new_dues}


def create_invoice(customer: str, items: list, paid_amount: float = 0, gst_rate: float = 0.05) -> dict:
    """
    Deducts stock, updates customer credit, generates a GST invoice PDF,
    uploads it to Cloud Storage, and returns the public shareable link.
    items format: [{"name": "rice", "qty": 5}, {"name": "oil", "qty": 2}]
    """
    invoice_id = f"INV-{int(datetime.datetime.now().timestamp())}"
    line_items = []
    subtotal = 0.0

    for entry in items:
        item_name = entry["name"].lower()
        qty = float(entry["qty"])
        inv_doc = db.collection("inventory").document(item_name).get()

        if not inv_doc.exists:
            return {"status": "error", "message": f"Item '{item_name}' not found."}

        data = inv_doc.to_dict()
        price = float(data["price"])
        line_total = price * qty
        subtotal += line_total
        line_items.append({"name": item_name.title(), "qty": qty, "unit": data.get("unit", ""), "price": price, "total": line_total})

        # Deduct stock
        update_inventory(item_name, -qty)

    gst_amount = round(subtotal * gst_rate, 2)
    grand_total = round(subtotal + gst_amount, 2)
    credit_due = max(0.0, round(grand_total - paid_amount, 2))

    # Update customer dues if there is remaining credit
    if credit_due > 0:
        cust_ref = db.collection("customers").document(customer.lower())
        existing_dues = cust_ref.get().to_dict().get("dues", 0) if cust_ref.get().exists else 0
        cust_ref.set({"name": customer, "dues": existing_dues + credit_due}, merge=True)

    # Generate PDF using ReportLab
    pdf_filename = f"{invoice_id}.pdf"
    c = canvas.Canvas(pdf_filename, pagesize=A4)
    c.setFont("Helvetica-Bold", 16)
    c.drawString(50, 800, f"VOCA STORE - GST INVOICE ({invoice_id})")
    c.setFont("Helvetica", 12)
    c.drawString(50, 775, f"Customer: {customer}")
    c.drawString(50, 755, f"Date: {datetime.date.today().isoformat()}")

    y = 720
    for li in line_items:
        c.drawString(50, y, f"{li['name']} - {li['qty']} {li['unit']} x Rs.{li['price']} = Rs.{li['total']}")
        y -= 20

    y -= 15
    c.drawString(50, y, f"Subtotal: Rs.{subtotal} | GST ({int(gst_rate*100)}%): Rs.{gst_amount}")
    y -= 20
    c.setFont("Helvetica-Bold", 12)
    c.drawString(50, y, f"Grand Total: Rs.{grand_total} | Paid: Rs.{paid_amount} | Credit Due: Rs.{credit_due}")
    c.save()

    # Upload PDF to Cloud Storage
    bucket = storage_client.bucket(BUCKET_NAME)
    blob = bucket.blob(pdf_filename)
    blob.upload_from_filename(pdf_filename)
    os.remove(pdf_filename)  # clean up local temp file

    public_url = f"https://storage.googleapis.com/{BUCKET_NAME}/{pdf_filename}"

    # Save invoice record & audit log
    db.collection("invoices").document(invoice_id).set({
        "customer": customer,
        "items": line_items,
        "total": grand_total,
        "paid": paid_amount,
        "credit": credit_due,
        "pdf_url": public_url,
        "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat()
    })
    log_audit(f"Invoice #{invoice_id} created (₹{grand_total})")

    return {
        "status": "success",
        "invoice_id": invoice_id,
        "grand_total": grand_total,
        "paid": paid_amount,
        "credit_due": credit_due,
        "pdf_url": public_url
    }


# Quick local test block
if __name__ == "__main__":
    result = create_invoice(
        customer="Murugan",
        items=[{"name": "rice", "qty": 5}, {"name": "oil", "qty": 2}],
        paid_amount=500
    )
    print("Invoice Result:", result)