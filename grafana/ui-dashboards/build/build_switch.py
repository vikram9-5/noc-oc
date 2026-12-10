import sys
from lib import *

F = 'device_type="Switch", host=~"$host"'
LOSS_TH = thresholds(("green", None), ("orange", 1), ("red", 20))
LAT_TH = thresholds(("green", None), ("orange", 0.1), ("red", 0.3))

def inst(metric, ref, win="10m", by="host"):
    return tgt(f'max by ({by}) (last_over_time({metric}{{{F}}}[{win}]))', ref, instant=True, fmt="table")

panels = []
y = 0
panels.append(row("Overview", y)); y += 1
panels += [
    stat("Switches", f'count(last_over_time(zabbix_host_alive{{{F}}}[10m]))', 0, y, w=3),
    stat("Reachable", f'sum(last_over_time(zabbix_icmpping{{{F}}}[10m]))', 3, y, w=3,
         th=thresholds(("green", None)), desc="ICMP ping = 1"),
    stat("Unreachable", f'count(last_over_time(zabbix_icmpping{{{F}}}[10m]) == 0) or vector(0)', 6, y, w=3,
         th=thresholds(("green", None), ("red", 1)), desc="ICMP ping = 0"),
    stat("SNMP Available", f'count(last_over_time(zabbix_zabbix_host_snmp_available{{{F}}}[10m]) == 1) or vector(0)',
         9, y, w=3, th=thresholds(("green", None))),
    stat("With Packet Loss", f'count(last_over_time(zabbix_icmppingloss{{{F}}}[10m]) > 0) or vector(0)', 12, y, w=4,
         th=thresholds(("green", None), ("orange", 1)), desc="Switches whose last ICMP check lost at least one packet"),
    stat("Avg Latency", f'avg(last_over_time(zabbix_icmppingsec{{{F}}}[10m]))', 16, y, w=4, unit="s", th=LAT_TH),
    stat("Max Latency", f'max(last_over_time(zabbix_icmppingsec{{{F}}}[10m]))', 20, y, w=4, unit="s", th=LAT_TH),
]
y += 4

panels.append(row("Switch Health", y)); y += 1
panels.append(table(
    "Switch Health",
    [tgt(f'max by (host, host_ip) (last_over_time(zabbix_host_alive{{{F}}}[10m]))', "A", instant=True, fmt="table"),
     inst("zabbix_icmpping", "B"), inst("zabbix_zabbix_host_snmp_available", "C"),
     inst("zabbix_icmppingsec", "D"), inst("zabbix_icmppingloss", "E"),
     inst("zabbix_system_net_uptime_sysuptime_0", "F", "30m")],
    0, y, 24, 9, "host",
    {"host": "Switch", "host_ip": "IP", "Value #A": "Monitored", "Value #B": "Ping", "Value #C": "SNMP",
     "Value #D": "Latency", "Value #E": "Packet loss", "Value #F": "Uptime"},
    [col("Monitored", [{"id": "custom.hidden", "value": True}]),
     col("Ping", [{"id": "mappings", "value": UP_MAP}, cell_bg()]),
     col("SNMP", [{"id": "mappings", "value": SNMP_MAP}, cell_bg()]),
     col("Latency", [{"id": "unit", "value": "s"}, {"id": "thresholds", "value": LAT_TH},
                     {"id": "custom.cellOptions", "value": {"type": "color-text"}}]),
     col("Packet loss", [{"id": "unit", "value": "percent"}, {"id": "thresholds", "value": LOSS_TH},
                         {"id": "custom.cellOptions", "value": {"type": "color-background"}}]),
     col("Uptime", [{"id": "unit", "value": "s"}, {"id": "mappings", "value": NODATA_ZERO}])],
    desc="Uptime shows 'No data' where the switch denies SNMP access to sysUpTime (authorizationError in Zabbix).",
    sort=[{"displayName": "Packet loss", "desc": True}]))
y += 9

panels.append(row("Availability", y)); y += 1
panels.append(timeline("Reachability History (ICMP)", [tgt(f'zabbix_icmpping{{{F}}}', legend="{{host}}")],
                       0, y, 24, 9, UP_MAP, thresholds(("red", None), ("green", 1))))
y += 9

panels.append(row("Connectivity", y)); y += 1
panels += [
    ts("Ping Response Time", [tgt(f'zabbix_icmppingsec{{{F}}}', legend="{{host}}")], 0, y, unit="s", h=9),
    ts("Packet Loss", [tgt(f'zabbix_icmppingloss{{{F}}}', legend="{{host}}")], 12, y, unit="percent", maxv=100, h=9,
       draw="bars"),
]
y += 9

panels.append(row("Uptime", y)); y += 1
panels.append(bargauge("Switch Uptime",
                       f'last_over_time(zabbix_system_net_uptime_sysuptime_0{{{F}}}[30m]) > 0',
                       0, y, 16, 9, "s", thresholds(("red", None), ("orange", 86400), ("green", 604800)),
                       desc="Red < 1 day (recent reboot), orange < 7 days. Switches that deny SNMP sysUpTime are omitted."))
panels.append(text("About interface data",
    "**Interface traffic / port status is not collected for these switches.**\n\n"
    "All 11 switches are linked to Zabbix's *Generic by SNMP* template, which has no "
    "interface discovery, so there are no `net.if.*` metrics in VictoriaMetrics for this "
    "dashboard to show.\n\n"
    "4 switches (BSMT-NOC, CORE SWITCH, DIST-CAM-WIFI, DISTRIBUTION-DT-POINT) "
    "also return `authorizationError` for SNMP system OIDs — their SNMP view/community "
    "needs to allow them.",
    16, y, 8, 9))
y += 9

d = dashboard("switch-monitoring-vm", "Switch Monitoring", ["switch", "network", "victoriametrics"],
              panels, [host_var("Switch", "Switch")])
save(d, sys.argv[1])
