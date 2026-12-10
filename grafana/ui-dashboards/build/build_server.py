import sys
from lib import *

F = 'device_type="Server", host=~"$host"'
MEM = '__name__=~"zabbix_vm_memory_util(ization)?"'
SWAP_FREE = '__name__=~"zabbix_system_(swap_pfree|swap_size_pfree)"'
UPTIME = '__name__=~"zabbix_system_uptime|zabbix_dell_server_hw_uptime_systempoweruptime"'
SWAP_TH = thresholds(("red", None), ("orange", 10), ("green", 25))
UPTIME_TH = thresholds(("red", None), ("orange", 86400), ("green", 604800))
DELL_MAP = vmap([(3, "OK", "green"), (4, "Non-critical", "orange"), (5, "Critical", "red"),
                 (6, "Non-recoverable", "red"), (1, "Other", "text"), (2, "Unknown", "text")])
VDISK_MAP = vmap([(2, "Online", "green"), (3, "Failed", "red"), (4, "Degraded", "orange"), (1, "Unknown", "text")])
BATT_MAP = vmap([(2, "Ready", "green"), (3, "Failed", "red"), (6, "Degraded", "orange"), (1, "Unknown", "text")])

# A server counts as reachable if ANY of its checks answer: Zabbix agent
# (Windows/Linux), SNMP (iDRAC/ESXi) or ICMP. zabbix_host_alive only means
# "enabled in Zabbix", so it can't be used for Up/Down.
REACH = (f'max by (host) ((last_over_time(zabbix_zabbix_host_agent_available{{{F}}}[10m]) == bool 1)'
         # SNMP availability is only re-stored when it changes, so its last
         # sample can be hours old while still being the current state.
         f' or (last_over_time(zabbix_zabbix_host_snmp_available{{{F}}}[7d]) == bool 1)'
         f' or last_over_time(zabbix_icmpping{{{F}}}[10m]))')

DELL_STATUS = ('__name__=~"zabbix_dell_server_(status_globalsystemstatus|cpu_status|memory_status|'
               'hw_physicaldisk_status|hw_diskarray_status|sensor_fan_status|sensor_psu_status|'
               'sensor_temp_status|voltage_status|net_if_status).*"')

def inst(sel, ref, win="10m"):
    return tgt(f'max by (host) (last_over_time({{{sel}, {F}}}[{win}]))', ref, instant=True, fmt="table")

panels = []
y = 0

# ── Overview ────────────────────────────────────────────────────────────────
panels.append(row("Overview", y)); y += 1
panels += [
    stat("Servers", f'count(last_over_time(zabbix_host_alive{{{F}}}[10m]))', 0, y, w=3),
    stat("Reachable", f'sum({REACH})', 3, y, w=3, th=thresholds(("green", None)),
         desc="Agent, SNMP or ICMP answering"),
    stat("Unreachable", f'count({REACH} == 0) or vector(0)', 6, y, w=3,
         th=thresholds(("green", None), ("red", 1))),
    stat("CPU > 90%", f'count(last_over_time(zabbix_system_cpu_util{{{F}}}[10m]) > 90) or vector(0)', 9, y, w=3,
         th=thresholds(("green", None), ("red", 1))),
    stat("Memory > 90%", f'count(last_over_time({{{MEM}, {F}}}[10m]) > 90) or vector(0)', 12, y, w=3,
         th=thresholds(("green", None), ("red", 1))),
    stat("Avg CPU", f'avg(last_over_time(zabbix_system_cpu_util{{{F}}}[10m]))', 15, y, w=3, unit="percent",
         th=PCT_TH, decimals=1),
    stat("Avg Memory", f'avg(last_over_time({{{MEM}, {F}}}[10m]))', 18, y, w=3, unit="percent", th=PCT_TH, decimals=1),
    stat("Hardware Issues", f'count(last_over_time({{{DELL_STATUS}, {F}}}[7h]) > 3) or vector(0)', 21, y, w=3,
         th=thresholds(("green", None), ("red", 1)),
         desc="Dell iDRAC components (disk, RAID, DIMM, fan, PSU, sensors) not in OK state"),
]
y += 4

# ── Health table ────────────────────────────────────────────────────────────
panels.append(row("Server Health", y)); y += 1
panels.append(table(
    "Server Health",
    [tgt(f'max by (host, host_ip) (last_over_time(zabbix_host_alive{{{F}}}[10m]))', "A", instant=True, fmt="table"),
     tgt(REACH, "B", instant=True, fmt="table"),
     inst('__name__="zabbix_system_cpu_util"', "C"),
     inst(MEM, "D"),
     inst(SWAP_FREE, "E"),
     inst('__name__="zabbix_perf_counter_en_system_processor_queue_length"', "F"),
     inst(UPTIME, "G", "30m")],
    0, y, 24, 12, "host",
    {"host": "Server", "host_ip": "IP", "Value #A": "Monitored", "Value #B": "Status", "Value #C": "CPU",
     "Value #D": "Memory", "Value #E": "Swap free", "Value #F": "CPU queue", "Value #G": "Uptime"},
    [col("Monitored", [{"id": "custom.hidden", "value": True}]),
     col("Status", [{"id": "mappings", "value": UP_MAP}, cell_bg()]),
     col("CPU", pct_gauge()), col("Memory", pct_gauge()),
     col("Swap free", [{"id": "unit", "value": "percent"}, {"id": "thresholds", "value": SWAP_TH},
                       {"id": "custom.cellOptions", "value": {"type": "color-text"}}]),
     col("CPU queue", [{"id": "thresholds", "value": thresholds(("green", None), ("orange", 5), ("red", 20))},
                       {"id": "custom.cellOptions", "value": {"type": "color-text"}}]),
     col("Uptime", [{"id": "unit", "value": "s"}, {"id": "mappings", "value": NODATA_ZERO}])],
    desc="CPU queue = Windows processor queue length (sustained > 2 per core means CPU saturation).",
    sort=[{"displayName": "CPU", "desc": True}]))
y += 12

# ── CPU & Memory ────────────────────────────────────────────────────────────
panels.append(row("CPU & Memory", y)); y += 1
panels += [
    ts("CPU Utilization", [tgt(f'zabbix_system_cpu_util{{{F}}}', legend="{{host}}")], 0, y, unit="percent", maxv=100, h=10),
    ts("Memory Utilization", [tgt(f'{{{MEM}, {F}}}', legend="{{host}}")], 12, y, unit="percent", maxv=100, h=10),
]
y += 10
panels += [
    ts("Swap / Page File Free", [tgt(f'{{{SWAP_FREE}, {F}}}', legend="{{host}}")], 0, y, unit="percent", maxv=100, h=9),
    ts("Windows CPU Queue Length", [tgt(f'zabbix_perf_counter_en_system_processor_queue_length{{{F}}}', legend="{{host}}")],
       12, y, h=9, desc="Threads waiting for CPU. Sustained values above ~2 x cores = CPU bottleneck."),
]
y += 9
panels += [
    ts("Windows Memory Pages/sec", [tgt(f'zabbix_perf_counter_en_memory_pages_sec{{{F}}}', legend="{{host}}")],
       0, y, h=8, desc="Hard page faults resolved from disk. Sustained high values = memory pressure."),
    ts("Linux Load Average (1m)", [tgt(f'zabbix_system_cpu_load_all_avg1{{{F}}}', legend="{{host}}")], 12, y, w=6, h=8,
       legend_right=False),
    ts("Linux CPU iowait / steal", [tgt(f'zabbix_system_cpu_util_iowait{{{F}}}', "A", legend="{{host}} iowait"),
                                    tgt(f'zabbix_system_cpu_util_steal{{{F}}}', "B", legend="{{host}} steal")],
       18, y, w=6, h=8, unit="percent", legend_right=False),
]
y += 8

# ── Disk & Network (agents that report it) ──────────────────────────────────
panels.append(row("Disk & Network", y)); y += 1
FS = (f'label_replace({{__name__=~"zabbix_vfs_fs_dependent_size_.*pused", {F}, item!~"FS \\\\[/etc/.*"}},'
      f' "fs", "$1", "item", "FS \\\\[(.*)\\\\]: .*")')
panels += [
    bargauge("Filesystem Used %", f'last_over_time({FS}[30m])', 0, y, 8, 8, "percent", PCT_TH,
             desc="Linux agents only — Windows servers return no filesystem data (vfs.fs.get is empty in Zabbix).",
             legend="{{host}} {{fs}}"),
    ts("Disk Utilization", [tgt(f'{{__name__=~"zabbix_vfs_dev_util_.*", {F}}}', legend="{{host}} {{item}}")],
       8, y, w=8, h=8, unit="percent", maxv=100, legend_right=False),
    ts("Disk Await", [tgt(f'{{__name__=~"zabbix_vfs_dev_(read|write)_await_.*", {F}}}', legend="{{host}} {{item}}")],
       16, y, w=8, h=8, unit="ms", legend_right=False),
]
y += 8
panels.append(ts("Network Traffic",
                 [tgt(f'{{__name__=~"zabbix_net_if_(in|out)_([a-z0-9]+|ifinoctets_[0-9]+|ifoutoctets_[0-9]+)", {F}}}',
                      legend="{{host}} · {{item}}")],
                 0, y, w=24, h=8, unit="bps",
                 desc="Linux agents and iDRAC SNMP only — Windows network discovery fails in Zabbix (WMI query timeout)."))
y += 8

# ── Dell hardware ───────────────────────────────────────────────────────────
panels.append(row("Dell Hardware (iDRAC)", y)); y += 1
panels.append(table(
    "Hardware Component Status",
    [tgt(f'max by (host, item) (last_over_time({{{DELL_STATUS}, {F}}}[7h]) > 0)', "A", instant=True, fmt="table")],
    0, y, 12, 12, "item",
    {"host": "Server", "item": "Component", "Value": "Status", "Value #A": "Status"},
    [col("Status", [{"id": "mappings", "value": DELL_MAP}, cell_bg()])],
    sort=[{"displayName": "Status", "desc": True}],
    order={"host": 0, "item": 1}))
panels += [
    ts("Temperatures", [tgt(f'{{__name__=~"zabbix_dell_server_sensor_temp_value.*", {F}}}', legend="{{host}} · {{item}}")],
       12, y, h=6, unit="celsius", legend_right=False),
    ts("Fan Speed", [tgt(f'{{__name__=~"zabbix_dell_server_sensor_fan_speed.*", {F}}}', legend="{{item}}")],
       12, y + 6, h=6, unit="rpm", legend_right=False),
]
y += 12
for i, (title, metric, mapping, name) in enumerate((
        ("RAID Virtual Disks", "hw_virtualdisk_status", VDISK_MAP, "State"),
        ("RAID Controller Battery", "hw_battery_status", BATT_MAP, "State"))):
    panels.append(table(
        title,
        [tgt(f'max by (host, item) (last_over_time({{__name__=~"zabbix_dell_server_{metric}.*", {F}}}[7h]))',
             "A", instant=True, fmt="table")],
        i * 12, y, 12, 4, "item",
        {"host": "Server", "item": "Component", "Value": name},
        [col(name, [{"id": "mappings", "value": mapping}, cell_bg()])],
        order={"host": 0, "item": 1}))
y += 4

# ── Uptime ──────────────────────────────────────────────────────────────────
panels.append(row("Uptime", y)); y += 1
panels.append(bargauge("Server Uptime", f'last_over_time({{{UPTIME}, {F}}}[30m]) > 0', 0, y, 16, 12, "s", UPTIME_TH,
                       desc="Red < 1 day (recent reboot), orange < 7 days."))
panels.append(text("Data not available",
    "Some servers have gaps because Zabbix itself isn't collecting the data:\n\n"
    "- **Windows servers — disk & network:** `vfs.fs.get` returns nothing and network "
    "discovery fails with *WMI query timeout*, so no filesystem or NIC traffic metrics exist.\n"
    "- **SGT-SRV-ESX01 — VMware metrics:** *No \"vmware collector\" processes started* "
    "(`ZBX_STARTVMWARECOLLECTORS` is not set on zabbix-server).\n"
    "- **DB01 — MySQL:** every `mysql.*` item is *Unsupported item key* (the Windows agent "
    "has no MySQL plugin), so there is no real MySQL data.\n"
    "- **SGT-SRV-ESX01 / BCP-ESXI01 — Dell hardware:** the SNMP agent answers *No Such Object* "
    "for the Dell OIDs.",
    16, y, 8, 12))
y += 12

d = dashboard("server-monitoring-vm", "Server Monitoring", ["server", "victoriametrics"],
              panels, [host_var("Server", "Server")])
save(d, sys.argv[1])
