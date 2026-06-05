"""VolTarget Bot Dashboard — port 5003"""
import os, json, sqlite3
from datetime import datetime
from flask import Flask, jsonify, render_template_string
from config import DASHBOARD_PORT, DASHBOARD_HOST, STATUS_FILE, DB_PATH

app = Flask(__name__)

HTML = """<!DOCTYPE html>
<html lang="en"><head>
<meta charset="UTF-8"/><title>VolTarget Bot</title>
<script src="https://cdn.tailwindcss.com"></script>
<style>
 body{background:#0a0f1e;color:#e2e8f0;font-family:'Segoe UI',sans-serif;}
 .card{background:#111827;border:1px solid #1f2937;border-radius:12px;padding:16px;}
 .green{color:#22c55e;} .red{color:#ef4444;} .yellow{color:#eab308;} .blue{color:#60a5fa;}
 .badge{padding:2px 8px;border-radius:99px;font-size:11px;}
 .buy-b{background:#14532d;color:#bbf7d0;} .sell-b{background:#7f1d1d;color:#fecaca;}
 .hold-b{background:#1e293b;color:#94a3b8;}
 .sig-card{border-radius:8px;padding:10px;margin:4px;flex:1;}
 .pulse{animation:pulse 2s infinite;}
 @keyframes pulse{0%,100%{opacity:1}50%{opacity:.5}}
 .scroll{max-height:220px;overflow-y:auto;}
 table{width:100%;border-collapse:collapse;font-size:12px;}
 th{color:#94a3b8;padding:5px 8px;text-align:left;border-bottom:1px solid #1f2937;}
 td{padding:5px 8px;border-bottom:1px solid #111827;}
</style></head>
<body class="p-4">

<div class="flex items-center justify-between mb-4">
 <div class="flex items-center gap-3">
  <div class="text-2xl font-bold">📊 VolTarget Bot</div>
  <div class="text-xs px-2 py-1 rounded bg-blue-900 text-blue-300">Volatility Targeting</div>
  <div id="live-badge" class="px-3 py-1 rounded-full text-sm font-semibold bg-green-900 text-green-300 pulse">● LIVE</div>
 </div>
 <div class="text-right">
  <div id="clock" class="text-lg font-mono text-blue-400"></div>
  <div id="last-upd" class="text-xs text-gray-500">–</div>
 </div>
</div>

<!-- KPIs -->
<div class="grid grid-cols-2 md:grid-cols-5 gap-3 mb-4">
 <div class="card"><div class="text-xs text-gray-400">CAPITAL</div><div id="capital" class="text-xl font-bold">–</div><div class="text-xs text-gray-500">₹1L → ₹10L</div></div>
 <div class="card"><div class="text-xs text-gray-400">DAY P&amp;L</div><div id="pnl" class="text-xl font-bold">–</div></div>
 <div class="card"><div class="text-xs text-gray-400">WIN RATE</div><div id="wr" class="text-xl font-bold">–</div><div id="trades" class="text-xs text-gray-500">–</div></div>
 <div class="card"><div class="text-xs text-gray-400">EXPECTANCY</div><div id="exp" class="text-xl font-bold">–</div><div class="text-xs text-gray-500">Target: +0.65</div></div>
 <div class="card"><div class="text-xs text-gray-400">SHARPE</div><div id="sharpe" class="text-xl font-bold">–</div><div id="sortino" class="text-xs text-gray-500">–</div></div>
</div>

<!-- Strategy metrics -->
<div class="card mb-4">
 <div class="text-sm font-semibold text-gray-300 mb-2">⚡ Volatility Targeting — Live Metrics</div>
 <div class="grid grid-cols-3 md:grid-cols-6 gap-3 text-center">
  <div><div class="text-xs text-gray-400">Target σ/day</div><div class="text-lg font-mono text-blue-400">0.80%</div></div>
  <div><div class="text-xs text-gray-400">VIX</div><div id="vix-val" class="text-lg font-mono">–</div></div>
  <div><div class="text-xs text-gray-400">Open Pos</div><div id="open-n" class="text-lg font-mono text-yellow-400">–</div></div>
  <div><div class="text-xs text-gray-400">Max DD</div><div id="max-dd" class="text-lg font-mono text-red-400">–</div></div>
  <div><div class="text-xs text-gray-400">Target WR</div><div class="text-lg font-mono text-green-400">55-65%</div></div>
  <div><div class="text-xs text-gray-400">Target RR</div><div class="text-lg font-mono text-green-400">1:2</div></div>
 </div>
</div>

<!-- Signals -->
<div class="card mb-4">
 <div class="text-sm font-semibold text-gray-300 mb-2">🔬 Signal Layer (Vol Regime · GARCH · Momentum · HTF)</div>
 <div id="signals-panel" class="flex flex-wrap gap-2">
  <div class="sig-card bg-gray-800 text-gray-400 text-xs">Waiting for signals...</div>
 </div>
</div>

<!-- Open positions + log -->
<div class="grid grid-cols-1 md:grid-cols-2 gap-3 mb-4">
 <div class="card">
  <div class="text-sm font-semibold text-gray-300 mb-2">📈 Open Positions</div>
  <div id="open-pos"><div class="text-gray-500 text-sm text-center py-4">No positions</div></div>
 </div>
 <div class="card">
  <div class="text-sm font-semibold text-gray-300 mb-2">📡 Signal Log</div>
  <div id="sig-log" class="scroll"><div class="text-gray-500 text-sm text-center py-4">Waiting...</div></div>
 </div>
</div>

<!-- Trade history -->
<div class="card mb-4">
 <div class="text-sm font-semibold text-gray-300 mb-2">📋 Trade History</div>
 <div style="overflow-x:auto">
  <table><thead><tr><th>Date</th><th>Symbol</th><th>Entry</th><th>Exit</th>
  <th>P&amp;L</th><th>Reason</th><th>σ</th><th>Size%</th></tr></thead>
  <tbody id="trades-body"><tr><td colspan="8" class="text-center text-gray-500">No trades yet</td></tr></tbody>
 </table></div>
</div>

<div class="text-center text-xs text-gray-600 mt-2">
 VolTarget Bot · Dalio Volatility Targeting · Port 5003 · Auto-refresh 5s
</div>

<script>
const R=5000;
function fmt(n,p='₹'){return n==null?'–':p+n.toLocaleString('en-IN',{minimumFractionDigits:2,maximumFractionDigits:2});}
function pnlCls(n){return n>0?'green':n<0?'red':'gray';}
function pc(v){return v==null?'–':(v*100).toFixed(1)+'%';}
function clock(){document.getElementById('clock').textContent=new Date().toLocaleTimeString('en-IN');}

async function refresh(){
 try{
  const d=await(await fetch('/api/status')).json();
  document.getElementById('capital').textContent='₹'+Math.round(d.capital||0).toLocaleString('en-IN');
  const pEl=document.getElementById('pnl');
  pEl.textContent=(d.day_pnl>=0?'+':'')+fmt(d.day_pnl);
  pEl.className='text-xl font-bold '+pnlCls(d.day_pnl);
  const wr=d.win_rate||0;
  const wrEl=document.getElementById('wr');
  wrEl.textContent=pc(wr);
  wrEl.className='text-xl font-bold '+(wr>=0.55?'green':wr>=0.4?'yellow':'red');
  document.getElementById('trades').textContent=(d.total_trades||0)+' trades';
  const exp=d.expectancy||0;
  const expEl=document.getElementById('exp');
  expEl.textContent=(exp>=0?'+':'')+exp.toFixed(2);
  expEl.className='text-xl font-bold '+(exp>=0.65?'green':exp>=0?'yellow':'red');
  document.getElementById('sharpe').textContent=(d.sharpe||0).toFixed(2);
  document.getElementById('sortino').textContent='Sortino '+(d.sortino||0).toFixed(2);
  document.getElementById('vix-val').textContent=(d.last_filter?.NIFTY?.details?.vix||'–');
  document.getElementById('open-n').textContent=d.open_trades||0;
  document.getElementById('max-dd').textContent=((d.max_dd||0)).toFixed(1)+'%';

  // Signals
  const sigs=d.last_signals||{};
  const panel=document.getElementById('signals-panel');
  let html='';
  for(const[u,arr] of Object.entries(sigs)){
   if(!arr||!arr.length) continue;
   arr.forEach(s=>{
    const bg=s.action==='BUY'?'#14532d':s.action==='SELL'?'#7f1d1d':'#1e293b';
    const cl=s.action==='BUY'?'#22c55e':s.action==='SELL'?'#ef4444':'#94a3b8';
    html+=`<div class="sig-card" style="background:${bg};border:1px solid ${cl};min-width:130px">
     <div class="flex justify-between"><span style="color:${cl};font-size:11px;font-weight:700">${s.name}</span>
     <span style="background:${bg};color:${cl};font-size:10px;padding:1px 6px;border-radius:99px">${s.action}</span></div>
     <div style="color:#94a3b8;font-size:10px;margin-top:4px">${(s.confidence*100).toFixed(0)}%</div>
     <div style="color:#475569;font-size:9px;margin-top:2px">${(s.reason||'').slice(0,40)}</div>
    </div>`;
   });
  }
  panel.innerHTML=html||'<div class="text-gray-500 text-xs">Waiting...</div>';

  // Open positions
  const ops=d.open_positions||[];
  document.getElementById('open-pos').innerHTML=ops.length?
   '<table><thead><tr><th>Symbol</th><th>Entry</th><th>SL</th><th>Size%</th></tr></thead><tbody>'+
   ops.map(p=>`<tr><td>${p.symbol}</td><td>₹${p.entry}</td><td class="red">₹${p.sl}</td><td>${p.vol_size}%</td></tr>`).join('')+
   '</tbody></table>':
   '<div class="text-gray-500 text-sm text-center py-4">No positions</div>';

  // Signal log
  const logs=d.signal_log||[];
  document.getElementById('sig-log').innerHTML=logs.length?
   [...logs].reverse().map(s=>`<div class="flex gap-2 text-xs py-1 border-b border-gray-800">
    <span class="text-gray-500">${s.time}</span>
    <span class="${s.action==='BUY'?'green':'red'}">${s.action}</span>
    <span>${s.symbol}</span>
    <span class="text-gray-500 truncate">${s.reason||''}</span>
   </div>`).join(''):
   '<div class="text-gray-500 text-xs text-center py-2">No signals yet</div>';

  // Trade history
  const th=d.trade_history||[];
  document.getElementById('trades-body').innerHTML=th.length?
   [...th].reverse().map(t=>{
    const p=t.net_pnl;
    return`<tr><td>${t.date||'–'}</td><td>${t.symbol||'–'}</td>
    <td>₹${t.entry_price||'–'}</td><td>₹${t.exit_price||'–'}</td>
    <td class="${pnlCls(p)}">${p!=null?(p>=0?'+':'')+p.toFixed(0):'–'}</td>
    <td class="text-gray-400">${t.exit_reason||'–'}</td>
    <td class="text-blue-400">${t.realized_vol?t.realized_vol.toFixed(4):'–'}</td>
    <td>${t.position_pct||'–'}%</td></tr>`;
   }).join(''):
   '<tr><td colspan="8" class="text-center text-gray-500">No trades yet</td></tr>';

  document.getElementById('last-upd').textContent='Updated '+new Date().toLocaleTimeString('en-IN');
 }catch(e){
  document.getElementById('live-badge').textContent='● OFFLINE';
  document.getElementById('live-badge').className='px-3 py-1 rounded-full text-sm font-semibold bg-red-900 text-red-300';
 }
}
setInterval(clock,1000); setInterval(refresh,R); clock(); refresh();
</script></body></html>"""

@app.route("/")
def index():
    return render_template_string(HTML)

@app.route("/api/status")
def api_status():
    data = {}
    if os.path.exists(STATUS_FILE):
        try:
            with open(STATUS_FILE) as f:
                data = json.load(f)
        except Exception:
            pass
    try:
        con = sqlite3.connect(DB_PATH)
        con.row_factory = sqlite3.Row
        rows = con.execute("""
            SELECT symbol,action,entry_price,exit_price,net_pnl,exit_reason,
                   trade_date,realized_vol,position_pct FROM trades
            WHERE exit_price IS NOT NULL ORDER BY entry_time DESC LIMIT 20
        """).fetchall()
        data["trade_history"] = [dict(r) for r in rows]
        row = con.execute("SELECT COUNT(*) t, SUM(profitable) w FROM trades WHERE exit_price IS NOT NULL").fetchone()
        total = row[0] or 0; wins = int(row[1] or 0)
        data.update({"total_trades":total,"wins":wins,"losses":total-wins,
                     "win_rate": round(wins/total,4) if total else 0})
        con.close()
    except Exception:
        data.setdefault("trade_history",[])
    data["server_time"] = datetime.now().isoformat()
    return jsonify(data)

def write_status(payload: dict):
    os.makedirs(os.path.dirname(STATUS_FILE), exist_ok=True)
    tmp = STATUS_FILE + ".tmp"
    try:
        with open(tmp,"w") as f:
            json.dump(payload, f, default=str)
        os.replace(tmp, STATUS_FILE)
    except Exception:
        pass

if __name__ == "__main__":
    print(f"\n{'='*50}\n  VolTarget Bot Dashboard\n  http://{DASHBOARD_HOST}:{DASHBOARD_PORT}\n{'='*50}\n")
    app.run(host=DASHBOARD_HOST, port=DASHBOARD_PORT, debug=False, use_reloader=False)
