"""Local four-role integration run. Start with runtime/venv/bin/python scripts/live_erp.py."""
import asyncio
import json
import os
from pathlib import Path
import secrets
import socket
import sys
import tempfile
import traceback

import httpx
import uvicorn
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse

HOST, PORT = "127.0.0.1", 8765
ORIGIN = f"http://{HOST}:{PORT}"
ROLES = ("optometrist", "doctor", "cashier", "head_office")
HOME = ["/exams/new", "/exams", "/visits", "/head-office"]


def verify(ok, message):
    if not ok:
        raise ValueError(message)


def create_runner(folder):
    # Never import the application before selecting disposable databases.
    verify("optiflow.config" not in sys.modules, "Start this script in a fresh process")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    for key in list(os.environ):
        if key.startswith("OPTIFLOW_"):
            del os.environ[key]
    cfg = Path(folder) / "config.yaml"
    cfg.write_text("node:\n  role: main\napp:\n  name: Eye World · TEST\n")
    os.environ.update(OPTIFLOW_CONFIG=str(cfg), OPTIFLOW_DATA_DIR=folder,
                      OPTIFLOW_DB=str(Path(folder) / "training.db"), OPTIFLOW_MODE="hq",
                      OPTIFLOW_NO_BACKUP="1", OPTIFLOW_SEED="demo", OPTIFLOW_TEST_MODE="1")
    from optiflow.main import app
    from optiflow import auth
    from optiflow.db import get_sessionmaker
    from optiflow.models import (Category, Doctor, EyeExam, LabJob, MaterialReturn, Patient, Prescription,
                                 Product, PurchaseOrder, Sale, SalesOrder, SalesOrderLine, Shift,
                                 StockRequest, StockRequestLine, Supplier, User, Visit)
    from optiflow.services import accounting, quality, orders
    from optiflow.services.common import stock_on_hand

    Session = get_sessionmaker("main")
    with Session() as db:
        users = [User(username="qa_" + role, full_name=role.replace("_", " ").title(),
                      role=role, shop_id=None if role == "head_office" else 1,
                      active=True, password_hash="-", must_change_password=False) for role in ROLES]
        db.add_all(users)
        db.commit()
        tokens = [auth.store.create(user) for user in users]
        optom, doctor = [db.query(Doctor).filter_by(speciality=s, active=True).first().id
                         for s in ("optometrist", "ophthalmologist")]
        supplier = db.query(Supplier).first().id

    async def request(seat, path, form=None, expected=303):
        # Run the installed application's router, authorization and database transactions.
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                base_url=f"http://{HOST}:{PORT+seat}", cookies={auth.SESSION_COOKIE: tokens[seat]}) as client:
            resp = await client.request("GET" if form is None else "POST", path, data=form)
        if resp.status_code != expected:
            detail = resp.text[:180] if resp.headers.get("content-type","").startswith("application/json") else ""
            raise ValueError(f"{ROLES[seat]} {path} returned {resp.status_code}, expected {expected}. {detail}")
        return resp

    async def journey(mode):
        tag = secrets.token_hex(3).upper()
        name = "Test Mira " + tag
        phone = "900" + str(secrets.randbelow(10000000)).zfill(7)
        power = dict(od_sphere="-2", os_sphere="-2", od_cylinder="-0.5", os_cylinder="-0.5",
                     od_axis=90, os_axis=90, pd_distance=63)
        def show(seat, message, opt=None, doc=None, shop=None, ho=None, done=False):
            return dict(seat=seat, message=message, pages=[opt,doc,shop,ho], done=done)
        yield show(0, f"{name} · New walk-in at branch 1", *HOME)
        result = await request(0, "/exams/new", dict(shop_id=1, patient_id=0, name=name, phone=phone,
            birth_date="04/05/1990", place="Aluva", gender="f", optometrist_id=optom,
            **{**power, "od_sphere":"-1.75"}))
        visit = result.headers["location"]
        with Session() as db:
            v = db.get(Visit, int(visit.split("/")[-1]))
            verify(v.stage == "doctor", "Visit did not reach the doctor")
            mrd = db.get(Patient, v.patient_id).mrd_no
        exam = f"/exams/{v.exam_id}"
        waiting = await request(1, "/exams", expected=200)
        verify(name in waiting.text, "Patient absent from doctor's waiting list")
        yield show(0, f"{mrd} · Eye test saved. Patient appeared in the doctor’s queue.", exam, "/exams", "/visits")
        prescribe = exam + "/prescribe"
        yield show(1, "Doctor reviews the optometrist’s measurements", doc=prescribe)
        if mode == "checks":
            await request(1, "/exams/new", {}, 403)
            await request(1, prescribe, {"doctor_id":doctor}, 409)
            await request(1, "/orders/new", expected=403)
            yield show(1, "Blocked a doctor entering a test, writing an empty prescription and opening sales")
        await request(1, prescribe, dict(**power, doctor_id=doctor, diagnosis="Test case",
                                         advice="Demo only", review_months=6))
        with Session() as db:
            rx = db.get(Prescription, v.prescription_id)
            verify(rx.prescribed_at and rx.right_sphere == -2 and rx.exam_id == v.exam_id
                   and db.get(EyeExam, v.exam_id).od_sphere == -1.75
                   and db.get(Visit, v.id).stage == "shop", "Prescription or visit link failed")
            lens_category = db.query(Category).filter_by(kind="lens", active=True).first().id
            lens = Product(sku="QA-"+tag, name="Test lens "+tag, kind="lens", price=1200, cost=400)
            if mode != "checks":
                db.add(lens)
                db.commit()
        yield show(1, f"{rx.number} · Right eye changed from −1.75 to −2.00. Original test preserved.",
                   opt="/exams?status=done", doc=exam, shop=visit)
        order_form = f"/orders/new?customer_id={v.customer_id}&patient_id={v.patient_id}&prescription_id={rx.id}"
        yield show(2, f"{name} · Shop opens the order with {rx.number}", shop=order_form)
        lines = [dict(product_id=lens.id, qty=2, unit_price=1200, rx_eye="ou",
                      rx_sph=rx.right_sphere, rx_cyl=rx.right_cylinder, rx_axis=rx.right_axis)]
        if mode == "checks":
            del lines[0]["product_id"]
            lines[0]["special"] = dict(category=lens_category, name="Custom single vision " + tag,
                a=52, b=38, dbl=18, ipd=63, rpd=31, lpd=32, rfh=20, lfh=21,
                frame="Metal", index="1.60", coating="Anti-reflective")
        result = await request(2, "/orders/new", dict(customer_id=v.customer_id, patient_id=v.patient_id,
                    prescription_id=rx.id, shop_id=1, lines=json.dumps(lines)))
        order = result.headers["location"]
        oid = int(order.split("/")[-1])
        def stage(expected):
            with Session() as db:
                actual = db.get(SalesOrder, oid).workflow_stage
                verify(actual == expected, f"Order stage {actual}, expected {expected}")
        with Session() as db:
            o = db.get(SalesOrder, oid)
            verify(db.get(Visit,v.id).order_id == oid and o.prescription_id == rx.id, "Order link failed")
            req = db.query(StockRequest).filter_by(order_id=oid).one()
            line = db.query(SalesOrderLine).filter_by(order_id=oid).one()
        if mode == "checks":
            page = await request(3, "/head-office", expected=200)
            verify("Anti-reflective" in page.text and "LFH 21 mm" in page.text and o.total == 2400,
                   "Special order details or GST-inclusive total missing")
        ho = "/head-office#"
        yield show(2, f"{o.number} · Two lenses unavailable. {req.number} sent to Head Office.",
                   shop=order, ho=ho+"requests")
        with Session() as db:
            existing = accounting.current_shift(db, 1)
        if not existing:
            if mode == "checks":
                await request(2, order+"/collect", dict(amount=400, method="cash"), 409)
                yield show(2, "Cash advance blocked while the drawer is closed", shop=order+"#payment")
            await request(2, "/pos/shift/open", dict(shop_id=1, order_id=oid, float=100))
        with Session() as db:
            shift = accounting.current_shift(db, 1)
        yield show(2, f"Shift #{shift.id} open · Opening float ₹{shift.opening_float:,.2f}", shop=order+"#payment")

        async def cash_up(received):
            if existing:  # Do not close a shift started outside this walkthrough.
                return
            counted = round(shift.opening_float + received, 2)
            await request(2, "/pos/shift/close", dict(shop_id=1, counted=counted))
            with Session() as db:
                closed = db.get(Shift, shift.id)
                verify(closed.status == "closed" and closed.expected_cash == counted, "Till did not balance")

        await request(2, order+"/collect", dict(amount=400, method="cash"))
        with Session() as db:
            due = orders.order_money(db, db.get(SalesOrder,oid))["due"]
            verify(due == round(o.total-400,2), "Advance did not reduce balance")
        yield show(2, f"₹400 advance recorded · ₹{due:,.2f} remaining", shop=order+"#payment")
        if mode == "early":
            page = await request(2, order, expected=200)
            verify("Deliver anyway?" in page.text, "Expected a delivery warning")
            yield show(2, "Testing the delivery override with no stock and a balance due", shop=order)
            await request(2, order+"/deliver", {f"deliver_{line.id}":2})
            stage("delivered")
            with Session() as db:
                count = stock_on_hand(db,line.product_id,1)
                balance = orders.order_money(db,db.get(SalesOrder,oid))["due"]
                status = db.get(StockRequest,req.id).status
            await cash_up(400)
            yield show(2, f"Override accepted · Stock {count:g} · ₹{balance:,.2f} due · Request {status}",
                       shop=order, ho=ho+"requests", done=True)
            return
        if mode == "checks":
            await request(2, "/head-office", expected=403)
            await request(2, order+"/deliver", {f"deliver_{line.id}":3}, 409)
            yield show(2, "Blocked cashier access to Head Office and delivery above the ordered quantity")
        for attempt in range(2):
            action = f"/head-office/requests/{req.id}"
            with Session() as db:
                item = db.query(StockRequestLine).filter_by(request_id=req.id).one()
            await request(3, action+"/order", {"supplier_id":supplier, f"cost_{item.id}":400})
            stage("sourcing")
            with Session() as db:
                po = db.get(PurchaseOrder, db.get(StockRequest, req.id).po_id)
            yield show(3, f"{po.number} · Head Office ordered both lenses from the supplier",
                       shop=order, ho=ho+"incoming")
            await request(3, f"/head-office/po/{po.id}/receive", {})
            stage("inward_qc")
            yield show(3, f"{po.number} delivered to Head Office · Awaiting goods check",
                       shop=order, ho=ho+"receiving")
            if mode != "return" or attempt:
                break
            await request(3, action+"/check", dict(result="fail", reason="Wrong power", return_reason="wrong_power"))
            with Session() as db:
                ret = db.query(MaterialReturn).filter_by(request_id=req.id).one()
                req = db.get(StockRequest, ret.replacement_id)
                verify(req.status == "pending", "No replacement request")
            yield show(3, f"Wrong power returned to supplier · Replacement {req.number} pending",
                       shop=order, ho=ho+"requests")
        with Session() as db:
            ticks = [k for k,_ in quality.inward_checks(db, db.get(StockRequest,req.id))]
        await request(3, action+"/check", dict(result="pass", tick=ticks))
        stage("sent_to_lab")
        with Session() as db:
            job = db.query(LabJob).filter_by(order_id=oid).one()
        lab = f"/lab/jobs/{job.id}"
        yield show(3, "Goods check passed · Head Office lab received the job", shop=order, ho=ho+"lab")
        for state in ("surfaced","edged","fitted"):
            await request(3, lab+"/status", dict(status=state))
            with Session() as db:
                verify(db.get(LabJob,job.id).status == state, "Lab stage failed")
            yield show(3, f"{o.number} · Lenses {state}", shop=order, ho=ho+"lab")
        stage("outward_qc")
        readings = dict(od_sph=-2, os_sph=-2, od_cyl=-0.5, os_cyl=-0.5, od_axis=90, os_axis=90,
                        result="pass", tick=["edge_polish","no_scratch","alignment"])
        if mode == "checks":
            await request(3, lab+"/check", {**readings, "od_sph":-2.5}, 409)
            stage("outward_qc")
            yield show(3, "Incorrect lens power blocked at final quality check")
        await request(3, lab+"/check", readings)
        stage("in_transit_to_branch")
        yield show(3, "Final check passed · Parcel dispatched to branch 1", shop=order+"#parcel", ho=ho+"outgoing")
        await request(2, order+"/parcel", dict(result="intact"))
        stage("ready_for_pickup")
        with Session() as db:
            verify(stock_on_hand(db,line.product_id,1)==2, "Branch did not receive both lenses")
        yield show(2, "Branch received both lenses intact · Ready for pickup", shop=order, ho=ho+"done")
        await request(2, order+"/collect", dict(amount=due, method="cash"))
        with Session() as db:
            verify(orders.order_money(db,db.get(SalesOrder,oid))["due"] == 0, "Balance remains")
        yield show(2, f"₹{due:,.2f} collected · Balance ₹0", shop=order+"#payment")
        await request(2, order+"/deliver", {f"deliver_{line.id}":2})
        stage("delivered")
        with Session() as db:
            sale = db.query(Sale).filter_by(order_id=oid).one()
            verify(db.get(Visit,v.id).stage == "done" and stock_on_hand(db,line.product_id,1)==0
                   and orders.order_money(db,db.get(SalesOrder,oid))["due"]==0, "Closing checks failed")
        invoice = f"/pos/invoice/{sale.id}"
        bill = await request(2, invoice, expected=200)
        verify(o.number in bill.text, "Invoice missing order reference")
        if not existing:
            await cash_up(400 + due)
            yield show(2, f"Shift #{shift.id} closed · Cash matched ₹{shift.opening_float+400+due:,.2f}",
                       shop=f"/pos?closed={shift.id}")
        yield show(2, f"{name} · {o.number} delivered · Invoice {sale.number} · ₹0 due · Visit closed",
                   shop=invoice, done=True)

    current = None
    key = None
    lock = asyncio.Lock()

    async def controller(scope, receive, send):
        nonlocal current, key
        if scope["type"] != "http":
            return await app(scope, receive, send)
        headers = dict(scope["headers"])
        seat = scope["server"][1] - PORT
        path = scope["path"]
        if headers.get(b"host") != f"{HOST}:{PORT+seat}".encode():
            response = PlainTextResponse("Local only", 403)
        elif seat == 0 and path == "/demo":
            response = HTMLResponse(PAGE, headers={"X-Frame-Options":"DENY","Cache-Control":"no-store"})
        elif seat == 0 and path.startswith("/demo/"):
            if scope["method"] != "POST" or headers.get(b"origin") != ORIGIN.encode():
                response = PlainTextResponse("Local controls only", 403)
            else:
                async with lock:
                    try:
                        command = path.split("/")[-1]
                        if command in ("full", "checks", "return", "early"):
                            current = journey(command)
                        elif not current or command != key:
                            raise ValueError("Run replaced or expired. Start a new run.")
                        event = await anext(current)
                        key = secrets.token_hex(12)
                        response = JSONResponse(dict(**event, key=key))
                    except Exception as exc:
                        traceback.print_exc()
                        response = JSONResponse(dict(error=str(exc) or type(exc).__name__), 409)
        else:
            # Cookies normally span ports. Give each pane a fixed temporary user
            # and allow only the local viewer to embed these ERP responses.
            scope["headers"] = [(k,v) for k,v in scope["headers"] if k != b"cookie"] + [
                (b"cookie", f"{auth.SESSION_COOKIE}={tokens[seat]}".encode())]

            async def frame(message):
                if message["type"] == "http.response.start":
                    message["headers"] = [(k, v.replace(b"frame-ancestors 'none'",
                        b"frame-ancestors " + ORIGIN.encode()) if k == b"content-security-policy" else v)
                        for k,v in message["headers"] if k not in (b"x-frame-options", b"set-cookie")]
                await send(message)
            return await app(scope, receive, frame)
        await response(scope, receive, send)
    return controller, journey, request


async def verify_all(journey, request):
    for mode in ("full", "return", "checks", "early"):
        async for event in journey(mode):
            print(mode, event["message"], flush=True)
            for seat, path in enumerate(event["pages"]):
                if path:
                    await request(seat, path, expected=200)
        verify(event["done"], "Incomplete run")


# Embedded so the live process does not depend on a separate viewer file.
PAGE = r"""<!doctype html>
<html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Eye World · Live ERP test</title>
<style>
*{box-sizing:border-box}
body{margin:0;height:100dvh;background:#101d30;color:#eef5ff;font:14px system-ui;display:flex;flex-direction:column}
header,section{display:flex;gap:6px;align-items:center}
header{padding:9px 10px;flex-wrap:wrap}
strong{margin-right:auto;font-size:16px}
button,select{font:600 13px system-ui;border-radius:6px;padding:6px 10px;cursor:pointer;background:#253957;color:inherit;border:1px solid #50617b}
button:hover{background:#40597a}
button:disabled{opacity:.6}
#play{background:#87ead2;color:#102238;min-width:70px}
output{padding:8px 12px;background:#1c354e;color:#adf3e4;font-weight:500;line-height:1.4}
main{flex:1;min-height:0;display:grid;grid-template:repeat(2,minmax(0,1fr))/repeat(2,minmax(0,1fr));gap:7px;padding:7px}
article{border:2px solid #344961;border-radius:9px;overflow:hidden;display:flex;flex-direction:column;background:white}
article.active{border-color:#70eac9}
section{background:#23354f;padding:4px 8px}
.active section{background:#0c655b}
section b{margin-right:auto}
section button{padding:3px 7px;font-size:12px}
div{flex:1;min-height:0;overflow:hidden}
iframe{border:none;transform-origin:top left;transform:scale(var(--scale));width:var(--size);height:var(--size)}
.big{position:fixed;inset:5px;z-index:1}
.big iframe{width:100%;height:100%;transform:none}
dialog{width:min(660px,95%);border:0;border-radius:12px;padding:16px;color:#13243a;max-height:85dvh}
dialog::backdrop{background:#06132399}
dialog button{float:right;color:white}
li{padding:8px 0;border-bottom:1px solid #dfe6ee;line-height:1.5}
@media(max-width:900px){header{padding:6px;gap:4px}strong{font-size:13px}button,select{padding:5px;font-size:12px}output{font-size:13px}}
</style>
<header><strong>Eye World · Test data</strong>
<select id="mode" aria-label="Workflow">
<option value="full">Patient to invoice</option><option value="return">Supplier return</option>
<option value="checks">Custom lenses &amp; blocked actions</option><option value="early">Delivery override</option>
<option value="all">Run all four</option></select>
<select id="speed" aria-label="Time per stage"><option value="4000">4 sec</option><option value="1600">Fast</option><option value="8500">Slow</option></select>
<button id="play">Run</button><button id="step">Step</button><button id="historyBtn">History</button>
</header>
<output aria-live="polite">Four ERP sessions · Dummy transactions only</output>
<main></main>
<dialog><button id="closeBtn">Close</button><h3>Workflow history</h3><ol></ol></dialog>
<script>
const $=s=>document.querySelector(s)
const mode=$('#mode'), play=$('#play'), step=$('#step'), log=$('ol'), dialog=$('dialog')
const labels=['Optometrist','Doctor','Cashier','Head Office']
const cards=labels.map((label,i)=>{
 const card=document.createElement('article')
 card.innerHTML='<section><b></b><button class="dashboard">Dashboard</button><button class="expand">Expand</button></section><div><iframe></iframe></div>'
 card.querySelector('b').textContent=label
 card.querySelector('iframe').title=label
 card.querySelector('.dashboard').onclick=e=>{
   pause()
   const frame=card.querySelector('iframe')
   if(frame.dataset.workflow){
     frame.src=frame.dataset.workflow
     delete frame.dataset.workflow
     e.target.textContent='Dashboard'
   }else{
     frame.dataset.workflow=frame.src
     frame.src='http://127.0.0.1:'+(8765+i)+'/dashboard'
     e.target.textContent='Back'
   }
 }
 card.querySelector('.expand').onclick=e=>{
   pause()
   e.target.textContent=card.classList.toggle('big')?'Restore':'Expand'
 }
 $('main').append(card)
 return card
})
function fit(){
 const scale=Math.max(.24,Math.min(1,(innerWidth-30)/2150))
 $('main').style.setProperty('--scale',scale)
 $('main').style.setProperty('--size',100/scale+'%')
}
fit()
addEventListener('resize',fit)
let running=false,timer,key='',remaining=[],number=0,scenario
function pause(){
 running=false
 clearTimeout(timer)
 play.textContent=key?'Resume':'Run'
}
function record(text){
 $('output').textContent=text
 const li=document.createElement('li')
 li.textContent=text
 log.append(li)
}
async function advance(){
 play.disabled=step.disabled=mode.disabled=true
 if(!key){
   remaining=mode.value==='all'?['full','return','checks','early']:[mode.value]
   key=remaining.shift()
 }
 if(key.length<12){
   number=0
   scenario=[...mode.options].find(o=>o.value===key).text
 }
 try{
   const r=await fetch('/demo/'+key,{method:'POST'})
   if(!r.ok && r.status!==409) throw Error('ERP returned HTTP '+r.status)
   const data=await r.json()
   if(data.error)throw Error(data.error)
   key=data.done?(remaining.shift()||''):data.key
   const label=data.done?'✓ '+scenario:scenario+' · '+(++number)
   record(label+' · '+labels[data.seat]+' — '+data.message)
   cards.forEach((card,i)=>{
     card.classList.toggle('active',i===data.seat)
     const frame=card.querySelector('iframe')
     const path=data.pages[i]||frame.dataset.workflow
     if(path){
       const url=new URL(path,'http://127.0.0.1:'+(8765+i))
       // Refresh even when only the Head Office tab fragment changes.
       url.searchParams.set('_run',Date.now())
       if(path==='/exams')url.searchParams.set('status','waiting')
       delete frame.dataset.workflow
       card.querySelector('.dashboard').textContent='Dashboard'
       frame.src=url.href
     }
   })
   if(!key){pause();play.textContent='Replay'}
   else if(running)timer=setTimeout(advance,Number($('#speed').value))
   else pause()
 }catch(err){
   record('Stopped · '+err.message)
   key='';pause()
 }finally{play.disabled=step.disabled=mode.disabled=false}
}
function run(){running=true;play.textContent='Pause';advance()}
play.onclick=()=>running?pause():run()
step.onclick=()=>{pause();advance()}
mode.onchange=()=>{pause();key='';run()}
$('#historyBtn').onclick=()=>{pause();dialog.showModal()}
$('#closeBtn').onclick=()=>dialog.close()
run()
</script></html>"""


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="eye-world-live-") as folder:
        viewer, journey, request = create_runner(folder)
        if "--verify" in sys.argv:
            asyncio.run(verify_all(journey, request))
        else:
            ports = [socket.create_server((HOST, PORT+i)) for i in range(4)]
            print(f"Open {ORIGIN}/demo", flush=True)
            uvicorn.Server(uvicorn.Config(viewer, proxy_headers=False, access_log=False)).run(sockets=ports)
