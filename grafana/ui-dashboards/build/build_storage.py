import sys
from lib import *

F = 'device_type="Storage", host=~"$host"'
LOSS_TH = thresholds(("green", None), ("orange", 1), ("red", 20))
LAT_TH = thresholds(("green", None), ("orange", 0.1), ("red", 0.3))
UPTIME_TH = thresholds(("red", None), ("orange", 86400), ("green", 604800))

def inst(metric, ref, win="10m"):
    return tgt(f'max by (host) (last_over_time({metric}{{{F}}}[{win}]))', ref, instant=True, fmt="table")

panels = []
y = 0
panels.append(row("Overview", y)); y += 1
panels += [
    stat("Storage Devices", f'count(last_over_time(zabbix_host_alive{{{F}}}[10m]))', 0, y, w=4),
    stat("Reachable", f'sum(last_over_time(zabbix_icmpping{{{F}}}[10m]))', 4, y, w=4,
         th=thresholds(("green", None)), desc="ICMP ping = 1"),
    stat("Unreachable", f'count(last_over_time(zabbix_icmpping{{{F}}}[10m]) == 0) or vector(0)', 8, y, w=4,
         th=thresholds(("green", None), ("red", 1))),
    stat("SNMP Available", f'count(last_over_time(zabbix_zabbix_host_snmp_available{{{F}}}[10m]) == 1) or vector(0)',
         12, y, w=4, th=thresholds(("green", None))),
    stat("Avg Latency", f'avg(last_over_time(zabbix_icmppingsec{{{F}}}[10m]))', 16, y, w=4, unit="s", th=LAT_TH),
    stat("Min Uptime", f'min(last_over_time(zabbix_system_hw_uptime_hrsystemuptime_0{{{F}}}[30m]) > 0)',
         20, y, w=4, unit="s", th=UPTIME_TH, desc="Shortest uptime across devices -- red means a reboot in the last 24h"),
]
y += 4

panels.append(row("Storage Health", y)); y += 1
panels.append(table(
    "Storage Health",
    [tgt(f'max by (host, host_ip) (last_over_time(zabbix_host_alive{{{F}}}[10m]))', "A", instant=True, fmt="table"),
     inst("zabbix_icmpping", "B"), inst("zabbix_zabbix_host_snmp_available", "C"),
     inst("zabbix_icmppingsec", "D"), inst("zabbix_icmppingloss", "E"),
     inst("zabbix_system_hw_uptime_hrsystemuptime_0", "F", "30m"),
     inst("zabbix_system_net_uptime_sysuptime_0", "G", "30m")],
    0, y, 24, 5, "host",
    {"host": "Device", "host_ip": "IP", "Value #A": "Monitored", "Value #B": "Ping", "Value #C": "SNMP",
     "Value #D": "Latency", "Value #E": "Packet loss", "Value #F": "Uptime (OS)", "Value #G": "Uptime (SNMP agent)"},
    [col("Monitored", [{"id": "custom.hidden", "value": True}]),
     col("Ping", [{"id": "mappings", "value": UP_MAP}, cell_bg()]),
     col("SNMP", [{"id": "mappings", "value": SNMP_MAP}, cell_bg()]),
     col("Latency", [{"id": "unit", "value": "s"}, {"id": "thresholds", "value": LAT_TH},
                     {"id": "custom.cellOptions", "value": {"type": "color-text"}}]),
     col("Packet loss", [{"id": "unit", "value": "percent"}, {"id": "thresholds", "value": LOSS_TH}, cell_bg()]),
     col("Uptime (OS)", [{"id": "unit", "value": "s"}, {"id": "mappings", "value": NODATA_ZERO}]),
     col("Uptime (SNMP agent)", [{"id": "unit", "value": "s"}, {"id": "mappings", "value": NODATA_ZERO}])]))
y += 5

panels.append(row("Availability & Connectivity", y)); y += 1
panels.append(timeline("Reachability History (ICMP)", [tgt(f'zabbix_icmpping{{{F}}}', legend="{{host}}")],
                       0, y, 24, 4, UP_MAP, thresholds(("red", None), ("green", 1))))
y += 4
panels += [
    ts("Ping Response Time", [tgt(f'zabbix_icmppingsec{{{F}}}', legend="{{host}}")], 0, y, w=8, unit="s", legend_right=False),
    ts("Packet Loss", [tgt(f'zabbix_icmppingloss{{{F}}}', legend="{{host}}")], 8, y, w=8, unit="percent",
       maxv=100, draw="bars", legend_right=False),
    ts("Uptime", [tgt(f'zabbix_system_hw_uptime_hrsystemuptime_0{{{F}}} / 86400', legend="{{host}}")], 16, y, w=8,
       unit="d", desc="Days since last boot (HOST-RESOURCES hrSystemUptime). A drop to ~0 = reboot.", legend_right=False),
]
y += 8

panels.append(text("About capacity / disk data",
    "**Volume capacity, disk health and RAID status are not collected for this NAS.**\n\n"
    "It is linked to Zabbix's *Generic by SNMP* template, which only polls ping, SNMP "
    "availability and uptime — so there are no disk/volume metrics in VictoriaMetrics for "
    "this dashboard to show. A vendor NAS template in Zabbix is needed for those.",
    0, y, 24, 4))
y += 4

d = dashboard("storage-monitoring-vm", "Storage Monitoring", ["storage", "nas", "victoriametrics"],
              panels, [host_var("Storage", "Device")])
save(d, sys.argv[1])
