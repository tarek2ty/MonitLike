"""
Monit Windows – Flask-based Task-Manager-like dashboard for Windows

Features
- Overview: CPU, Memory, Disk (C:) + uptime + top processes (auto refresh)
- Processes tab: live process list with search, kill/terminate, set priority (low/normal/high)
- Services tab: list Windows services with search + Start/Stop/Restart (PowerShell)
- Theme toggle (light/dark)
- Runs on port 848

Requirements
  pip install flask psutil
Run as Administrator to control services / change priorities across the system.
"""

import datetime
import platform
import re
import time
import threading
import subprocess

import psutil
from flask import Flask, jsonify, render_template_string, request

app = Flask(__name__)

# -------------------- CPU sampler (per-process) --------------------
# We maintain a lightweight background sampler to compute per-process CPU%
# without blocking endpoints. This mimics Task Manager behavior.
PROC_CPU = {}           # pid -> cpu_percent (can exceed 100 on multi-core)
PROC_CPU_LOCK = threading.Lock()


def _proc_cpu_sampler(sample_every: float = 2.0):
    prev_times = {}
    prev_t = None
    while True:
        try:
            now_t = time.time()
            snap = {}
            for p in psutil.process_iter(["pid"]):
                pid = p.info["pid"]
                try:
                    t = p.cpu_times()
                    snap[pid] = (t.user + t.system)
                except Exception:
                    continue
            if prev_times and prev_t is not None:
                dt = max(0.001, now_t - prev_t)
                with PROC_CPU_LOCK:
                    PROC_CPU.clear()
                    for pid, t in snap.items():
                        if pid in prev_times:
                            delta = t - prev_times[pid]
                            cpu = max(0.0, (delta / dt) * 100.0)  # can be >100 on multi-core
                            PROC_CPU[pid] = cpu
            prev_times = snap
            prev_t = now_t
        except Exception:
            # Ignore sampler errors
            pass
        time.sleep(sample_every)


sampler_thread = threading.Thread(target=_proc_cpu_sampler, args=(2.0,), daemon=True)
sampler_thread.start()


# -------------------- HTML Template --------------------
TEMPLATE = r"""
<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Monit Windows</title>
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.2/dist/css/bootstrap.min.css" rel="stylesheet">
  <style>
    .stat-label { color: #888; font-size: 0.95em; }
    .stat-val { font-size: 1.2em; font-weight: 600; }
    .fade-in { animation: fadeIn 0.5s; }
    @keyframes fadeIn { from {opacity:0} to {opacity:1} }
    .tab-content > .tab-pane { min-height: 360px; }
    .theme-toggle-btn{ border:none;background:none;font-size:1.3em;cursor:pointer }
    .badge-pill{ border-radius: 999px; }
    .table thead th{ position:sticky; top:0; background: var(--bs-body-bg); }
    .smallmuted{ font-size:.85em; color:#6c757d }
  </style>
</head>
<body>
  <div class="container py-4 fade-in">
    <div class="d-flex justify-content-between align-items-center mb-3">
      <h3 class="mb-0">Monit Windows</h3>
      <button class="theme-toggle-btn" id="themeToggleBtn" title="Toggle dark/light">🌙</button>
    </div>

    <!-- Overview / Cluster (localhost) -->
    <div class="mb-4">
      <h5 class="mb-2">Overview (localhost)</h5>
      <div class="row g-3">
        <div class="col-md-3">
          <div class="p-2 rounded border">
            <div class="stat-label">CPU</div>
            <div class="stat-val" id="ovCpu">-</div>
          </div>
        </div>
        <div class="col-md-3">
          <div class="p-2 rounded border">
            <div class="stat-label">Memory</div>
            <div class="stat-val" id="ovMem">-</div>
          </div>
        </div>
        <div class="col-md-3">
          <div class="p-2 rounded border">
            <div class="stat-label">Disk (C:)</div>
            <div class="stat-val" id="ovDisk">-</div>
          </div>
        </div>
        <div class="col-md-3">
          <div class="p-2 rounded border">
            <div class="stat-label">Uptime</div>
            <div class="stat-val" id="ovUptime">-</div>
          </div>
        </div>
      </div>
      <div class="smallmuted mt-1" id="ovUpdated"></div>
    </div>

    <!-- Tabs -->
    <ul class="nav nav-tabs mb-3" role="tablist">
      <li class="nav-item" role="presentation">
        <button class="nav-link active" data-bs-toggle="tab" data-bs-target="#tab-system" type="button" role="tab">System</button>
      </li>
      <li class="nav-item" role="presentation">
        <button class="nav-link" data-bs-toggle="tab" data-bs-target="#tab-processes" type="button" role="tab">Processes</button>
      </li>
      <li class="nav-item" role="presentation">
        <button class="nav-link" data-bs-toggle="tab" data-bs-target="#tab-services" type="button" role="tab">Services</button>
      </li>
    </ul>

    <div class="tab-content">
      <!-- System -->
      <div class="tab-pane fade show active" id="tab-system" role="tabpanel">
        <h6>Top Processes (by CPU)</h6>
        <div class="table-responsive" style="max-height:420px;">
          <table class="table table-sm table-hover align-middle">
            <thead>
              <tr><th>PID</th><th>Name</th><th>CPU%</th><th>Mem%</th></tr>
            </thead>
            <tbody id="topProcBody"></tbody>
          </table>
        </div>
      </div>

      <!-- Processes -->
      <div class="tab-pane fade" id="tab-processes" role="tabpanel">
        <div class="d-flex align-items-center gap-2 mb-2">
          <input id="procSearch" class="form-control form-control-sm" placeholder="Search processes by name/user..." style="max-width:320px">
          <button class="btn btn-sm btn-outline-secondary" id="refreshProc">Refresh</button>
        </div>
        <div class="table-responsive" style="max-height:520px;">
          <table class="table table-sm table-hover align-middle">
            <thead>
              <tr><th>PID</th><th>Name</th><th>User</th><th>CPU%</th><th>Mem%</th><th>Status</th><th>Started</th><th>Priority</th><th>Action</th></tr>
            </thead>
            <tbody id="procBody"></tbody>
          </table>
        </div>
      </div>

      <!-- Services -->
      <div class="tab-pane fade" id="tab-services" role="tabpanel">
        <div class="d-flex align-items-center gap-2 mb-2">
          <input id="svcSearch" class="form-control form-control-sm" placeholder="Search services (name/display)" style="max-width:320px">
          <button class="btn btn-sm btn-outline-info" id="refreshSvc">Refresh</button>
        </div>
        <div class="table-responsive" style="max-height:520px;">
          <table class="table table-sm table-hover align-middle">
            <thead>
              <tr><th>Name</th><th>Display</th><th>Status</th><th>Action</th></tr>
            </thead>
            <tbody id="svcBody"></tbody>
          </table>
        </div>
        <div class="smallmuted mt-1" id="svcUpdated"></div>
      </div>
    </div>
  </div>

  <script src="https://cdn.jsdelivr.net/npm/bootstrap@5.3.2/dist/js/bootstrap.bundle.min.js"></script>
  <script>
    // Theme toggle with localStorage
    let theme = localStorage.getItem('theme') || 'dark';
    function applyTheme() {
      const dark = theme === 'dark';
      document.body.classList.toggle('bg-dark', dark);
      document.body.classList.toggle('text-light', dark);
      document.body.classList.toggle('bg-light', !dark);
      document.body.classList.toggle('text-dark', !dark);
      document.getElementById('themeToggleBtn').textContent = dark ? '🌙' : '☀️';
    }
    document.getElementById('themeToggleBtn').onclick = () => {
      theme = (theme === 'dark') ? 'light' : 'dark';
      localStorage.setItem('theme', theme);
      applyTheme();
    };
    applyTheme();

    // Overview + Top processes (auto-refresh)
    async function fetchOverview() {
      const r = await fetch('/api/metrics');
      if(!r.ok) return;
      const d = await r.json();
      document.getElementById('ovCpu').textContent = d.cpu + '%';
      document.getElementById('ovMem').innerHTML = `${d.mem.percent}% <span class="smallmuted">(${d.mem.used} / ${d.mem.total})</span>`;
      document.getElementById('ovDisk').innerHTML = `${d.disk.percent}% <span class="smallmuted">(${d.disk.used} / ${d.disk.total})</span>`;
      document.getElementById('ovUptime').textContent = d.sys.uptime;
      document.getElementById('ovUpdated').textContent = 'Updated: ' + d.now + (d.net ? ` | Net: ↑${d.net.up} / ↓${d.net.down}` : '');

      // top processes
      const body = document.getElementById('topProcBody');
      body.innerHTML = '';
      d.top_procs.forEach(p => {
        const tr = document.createElement('tr');
        tr.innerHTML = `<td>${p.pid}</td><td>${p.name}</td><td>${p.cpu.toFixed(1)}</td><td>${p.mem.toFixed(1)}</td>`;
        body.appendChild(tr);
      });
    }
    fetchOverview();
    setInterval(fetchOverview, 4000);

    // Processes tab
    let procSearch = '';
    async function fetchProcesses() {
      const r = await fetch('/api/processes');
      if(!r.ok) return;
      const d = await r.json();
      const body = document.getElementById('procBody');
      body.innerHTML = '';
      const q = procSearch.toLowerCase();
      d.processes
        .filter(p => !q || (p.name && p.name.toLowerCase().includes(q)) || (p.username && p.username.toLowerCase().includes(q)))
        .forEach(p => {
          const tr = document.createElement('tr');
          const pri = p.priority || 'normal';
          tr.innerHTML = `
            <td>${p.pid}</td>
            <td>${p.name||''}</td>
            <td>${p.username||''}</td>
            <td>${(p.cpu||0).toFixed(1)}</td>
            <td>${(p.mem||0).toFixed(1)}</td>
            <td>${p.status||''}</td>
            <td>${p.create_time||''}</td>
            <td>
              <select class="form-select form-select-sm" onchange="setPriority(${p.pid}, this.value)">
                <option value="low" ${pri==='low'?'selected':''}>low</option>
                <option value="normal" ${pri==='normal'?'selected':''}>normal</option>
                <option value="high" ${pri==='high'?'selected':''}>high</option>
              </select>
            </td>
            <td>
              <button class="btn btn-sm btn-outline-danger" onclick="endTask(${p.pid})">End</button>
            </td>`;
          body.appendChild(tr);
        });
    }
    document.getElementById('procSearch').addEventListener('input', e=>{ procSearch = e.target.value; fetchProcesses(); });
    document.getElementById('refreshProc').onclick = fetchProcesses;
    // Auto-refresh processes every 5s
    setInterval(fetchProcesses, 5000);
    fetchProcesses();

    async function endTask(pid){
      if(!confirm('Kill process '+pid+'?')) return;
      const r = await fetch('/api/process/kill/'+pid, {method:'POST'});
      const d = await r.json();
      if(!d.ok) alert('Failed: '+(d.msg||'unknown error'));
      fetchProcesses();
    }
    async function setPriority(pid, level){
      const r = await fetch('/api/process/nice/'+pid+'/'+level, {method:'POST'});
      const d = await r.json();
      if(!d.ok) alert('Failed: '+(d.msg||'unknown error'));
      fetchProcesses();
    }

    // Services tab (manual refresh)
    let svcSearch = '';
    async function fetchServices(){
      const r = await fetch('/api/services');
      if(!r.ok) return;
      const d = await r.json();
      const body = document.getElementById('svcBody');
      body.innerHTML = '';
      const q = svcSearch.toLowerCase();
      d.services
        .filter(s => !q || (s.name && s.name.toLowerCase().includes(q)) || (s.display_name && s.display_name.toLowerCase().includes(q)))
        .forEach(s => {
          const st = s.status;
          const disStart = (st==='running') ? 'disabled' : '';
          const disStop  = (st!=='running') ? 'disabled' : '';
          const tr = document.createElement('tr');
          tr.innerHTML = `
            <td>${s.name}</td>
            <td>${s.display_name||''}</td>
            <td><span class="badge ${st==='running'?'bg-success':'bg-secondary'} badge-pill">${st}</span></td>
            <td>
              <button class="btn btn-sm btn-outline-success me-1" ${disStart} onclick="svcAction('${s.name}','start')">Start</button>
              <button class="btn btn-sm btn-outline-warning me-1" ${disStop} onclick="svcAction('${s.name}','stop')">Stop</button>
              <button class="btn btn-sm btn-outline-info" onclick="svcAction('${s.name}','restart')">Restart</button>
            </td>`;
          body.appendChild(tr);
        });
      document.getElementById('svcUpdated').textContent = 'Updated: '+d.now;
    }
    document.getElementById('svcSearch').addEventListener('input', e=>{ svcSearch = e.target.value; fetchServices(); });
    document.getElementById('refreshSvc').onclick = fetchServices;
  </script>
</body>
</html>
"""


# -------------------- Helpers --------------------

def _bytes2human(n):
    symbols = ("B","KB","MB","GB","TB","PB")
    step = 1024.0
    i = 0
    while n >= step and i < len(symbols)-1:
        n /= step
        i += 1
    return f"{n:.1f} {symbols[i]}"


def _human(seconds):
    return str(datetime.timedelta(seconds=int(seconds)))


# -------------------- Routes --------------------

@app.route("/")
def home():
    return render_template_string(TEMPLATE)


_prev_net = {"t": None, "sent": None, "recv": None}

@app.route("/api/metrics")
def api_metrics():
    # Overview metrics
    cpu = psutil.cpu_percent(interval=0.2)
    mem = psutil.virtual_memory()
    try:
        disk = psutil.disk_usage("C:\\")
    except Exception:
        disk = psutil.disk_usage("/")

    # Network rates (KB/s)
    global _prev_net
    nio = psutil.net_io_counters()
    now = time.time()
    up = down = None
    if _prev_net["t"] is not None:
        dt = max(0.001, now - _prev_net["t"])
        up = (nio.bytes_sent - _prev_net["sent"]) / dt / 1024.0
        down = (nio.bytes_recv - _prev_net["recv"]) / dt / 1024.0
    _prev_net = {"t": now, "sent": nio.bytes_sent, "recv": nio.bytes_recv}

    # Top processes by CPU from sampler
    procs = []
    with PROC_CPU_LOCK:
        cpu_map = PROC_CPU.copy()
    for p in psutil.process_iter(["pid","name","memory_percent"]):
        pid = p.info["pid"]
        procs.append({
            "pid": pid,
            "name": p.info.get("name"),
            "cpu": cpu_map.get(pid, 0.0),
            "mem": p.info.get("memory_percent", 0.0) or 0.0,
        })
    procs.sort(key=lambda x: x["cpu"], reverse=True)

    data = {
        "sys": {
            "uptime": _human(time.time() - psutil.boot_time()),
        },
        "cpu": round(cpu, 1),
        "mem": {
            "percent": round(mem.percent, 1),
            "used": _bytes2human(mem.used),
            "total": _bytes2human(mem.total),
        },
        "disk": {
            "percent": round(disk.percent, 1),
            "used": _bytes2human(disk.used),
            "total": _bytes2human(disk.total),
        },
        "net": {"up": f"{up:.1f} KB/s" if up is not None else None,
                 "down": f"{down:.1f} KB/s" if down is not None else None},
        "top_procs": procs[:15],
        "now": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    return jsonify(data)


@app.route("/api/processes")
def api_processes():
    # Full process list (trimmed fields)
    with PROC_CPU_LOCK:
        cpu_map = PROC_CPU.copy()
    out = []
    for p in psutil.process_iter(["pid","name","username","status","memory_percent","create_time"]):
        try:
            pid = p.info["pid"]
            # Priority (Windows): map numeric to label using psutil constants if available
            pri_label = "normal"
            try:
                pri = p.nice()
                # psutil constants exist on Windows
                if pri == psutil.IDLE_PRIORITY_CLASS:
                    pri_label = "low"
                elif pri in (psutil.NORMAL_PRIORITY_CLASS, psutil.BELOW_NORMAL_PRIORITY_CLASS):
                    pri_label = "normal"
                elif pri in (psutil.HIGH_PRIORITY_CLASS, psutil.ABOVE_NORMAL_PRIORITY_CLASS):
                    pri_label = "high"
                elif pri == psutil.REALTIME_PRIORITY_CLASS:
                    pri_label = "high"
            except Exception:
                pass
            ct = p.info.get("create_time")
            started = datetime.datetime.fromtimestamp(ct).strftime("%H:%M:%S") if ct else ""
            out.append({
                "pid": pid,
                "name": p.info.get("name"),
                "username": p.info.get("username"),
                "status": p.info.get("status"),
                "mem": p.info.get("memory_percent") or 0.0,
                "cpu": cpu_map.get(pid, 0.0),
                "create_time": started,
                "priority": pri_label,
            })
        except Exception:
            continue
    # Sort by CPU desc
    out.sort(key=lambda x: x["cpu"], reverse=True)
    return jsonify({"processes": out, "now": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")})


@app.route("/api/process/kill/<int:pid>", methods=["POST"])
def api_process_kill(pid):
    try:
        p = psutil.Process(pid)
        p.kill()
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "msg": str(e)})


@app.route("/api/process/nice/<int:pid>/<level>", methods=["POST"])
def api_process_nice(pid, level):
    try:
        p = psutil.Process(pid)
        lvl = level.lower()
        if lvl == "low":
            p.nice(psutil.IDLE_PRIORITY_CLASS)
        elif lvl == "normal":
            p.nice(psutil.NORMAL_PRIORITY_CLASS)
        elif lvl == "high":
            p.nice(psutil.HIGH_PRIORITY_CLASS)
        else:
            return jsonify({"ok": False, "msg": "invalid level"})
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "msg": str(e)})


# -------------------- Windows Services --------------------
_name_re = re.compile(r"^[A-Za-z0-9_.\-]+$")  # basic validation for service Name (not display name)


def _powershell_service(action: str, name: str):
    # Use PowerShell to control the service. Requires Administrator.
    # We accept the *service name* (e.g., 'Spooler'), not the display name.
    if not _name_re.match(name or ""):
        return False, "invalid service name"
    if action == "start":
        cmd = ["powershell", "-NoProfile", "-Command", f"Start-Service -Name '{name}'"]
    elif action == "stop":
        cmd = ["powershell", "-NoProfile", "-Command", f"Stop-Service -Name '{name}' -Force"]
    elif action == "restart":
        cmd = ["powershell", "-NoProfile", "-Command", f"Restart-Service -Name '{name}' -Force"]
    else:
        return False, "invalid action"
    try:
        cp = subprocess.run(cmd, capture_output=True, text=True)
        if cp.returncode == 0:
            return True, ""
        return False, (cp.stderr or cp.stdout).strip()
    except Exception as e:
        return False, str(e)


@app.route("/api/services")
def api_services():
    try:
        services = []
        for s in psutil.win_service_iter():
            try:
                d = s.as_dict()
                services.append({
                    "name": d.get("name"),
                    "display_name": d.get("display_name"),
                    "status": d.get("status"),  # running, stopped, start_pending, etc.
                })
            except Exception:
                continue
        return jsonify({"services": services, "now": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
    except Exception as e:
        return jsonify({"services": [], "error": str(e)})


@app.route("/api/service/<name>/<action>", methods=["POST"])
def api_service_action(name, action):
    ok, msg = _powershell_service(action, name)
    return jsonify({"ok": ok, "msg": msg})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=848, debug=True)
