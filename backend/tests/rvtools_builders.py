"""Synthetic RVTools-like inventories: full vInfo header sets of two eras, multi-sheet workbooks
and the same data saved as CSV the way Excel saves it. Everything is generated in memory; the
names, addresses and identifiers are made up.

The header lists follow the vInfo tab of RVTools 4.x (MiB columns, "Total disk capacity MiB",
"SRM Placeholder") and RVTools 3.x (MB columns, no total disk capacity column).
"""

from __future__ import annotations

import csv
import io
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from openpyxl import Workbook

VINFO_4X = [
    "VM",
    "Powerstate",
    "Template",
    "SRM Placeholder",
    "Config status",
    "DNS Name",
    "Connection state",
    "Guest state",
    "Heartbeat",
    "Consolidation Needed",
    "PowerOn",
    "Suspended To Memory",
    "Suspend time",
    "Suspend Interval",
    "Creation date",
    "Change Version",
    "CPUs",
    "Overall Cpu Readiness",
    "Memory",
    "Active Memory",
    "NICs",
    "Disks",
    "Total disk capacity MiB",
    "Fixed Passthru HotPlug",
    "min Required EVC Mode Key",
    "Latency Sensitivity",
    "Op Notification Timeout",
    "EnableUUID",
    "CBT",
    "Primary IP Address",
    *[f"Network #{n}" for n in range(1, 9)],
    "Num Monitors",
    "Video Ram KiB",
    "Resource pool",
    "Folder ID",
    "Folder",
    "vApp",
    "DAS protection",
    "FT State",
    "FT Role",
    "FT Latency",
    "FT Bandwidth",
    "FT Sec. Latency",
    "Vm Failover In Progress",
    "Provisioned MiB",
    "In Use MiB",
    "Unshared MiB",
    "HA Restart Priority",
    "HA Isolation Response",
    "HA VM Monitoring",
    "Cluster rule(s)",
    "Cluster rule name(s)",
    "Boot Required",
    "Boot delay",
    "Boot retry delay",
    "Boot retry enabled",
    "Boot BIOS setup",
    "Reboot PowerOff",
    "EFI Secure boot",
    "Firmware",
    "HW version",
    "HW upgrade status",
    "HW upgrade policy",
    "HW target",
    "Path",
    "Log directory",
    "Snapshot directory",
    "Suspend directory",
    "Annotation",
    "Backup Policy",
    "Owner",
    "Datacenter",
    "Cluster",
    "Host",
    "OS according to the configuration file",
    "OS according to the VMware Tools",
    "Customization Info",
    "Guest Detailed Data",
    "VM ID",
    "SMBIOS UUID",
    "VM UUID",
    "VI SDK Server type",
    "VI SDK API Version",
    "VI SDK Server",
    "VI SDK UUID",
]

VINFO_3X = [
    "VM",
    "Powerstate",
    "Template",
    "Config status",
    "DNS Name",
    "Connection state",
    "Guest state",
    "Heartbeat",
    "Consolidation Needed",
    "PowerOn",
    "Suspend time",
    "Change Version",
    "CPUs",
    "Memory",
    "NICs",
    "Disks",
    "min Required EVC Mode Key",
    "Latency Sensitivity",
    "EnableUUID",
    "CBT",
    "Primary IP Address",
    *[f"Network #{n}" for n in range(1, 5)],
    "Resource pool",
    "Folder",
    "vApp",
    "DAS protection",
    "FT State",
    "FT Latency",
    "FT Bandwidth",
    "FT Sec. Latency",
    "Provisioned MB",
    "In Use MB",
    "Unshared MB",
    "HA Restart Priority",
    "HA Isolation Response",
    "HA VM Monitoring",
    "Cluster rule(s)",
    "Cluster rule name(s)",
    "Boot Required",
    "Boot delay",
    "Boot retry delay",
    "Boot retry enabled",
    "Boot BIOS setup",
    "Firmware",
    "HW version",
    "HW upgrade status",
    "HW upgrade policy",
    "HW target",
    "Path",
    "Annotation",
    "Datacenter",
    "Cluster",
    "Host",
    "OS according to the configuration file",
    "OS according to the VMware Tools",
    "VM ID",
    "VM UUID",
    "VI SDK Server type",
    "VI SDK API Version",
    "VI SDK Server",
    "VI SDK UUID",
]

VCPU_4X = [
    "VM",
    "Powerstate",
    "Template",
    "SRM Placeholder",
    "CPUs",
    "Sockets",
    "Cores p/s",
    "Max",
    "Overall",
    "Level",
    "Shares",
    "Reservation",
    "Entitlement",
    "DRS Entitlement",
    "Limit",
    "Hot Add",
    "Hot Remove",
    "Annotation",
    "Datacenter",
    "Cluster",
    "Host",
    "Folder",
    "OS according to the configuration file",
    "OS according to the VMware Tools",
    "VM ID",
    "VM UUID",
    "VI SDK Server",
    "VI SDK UUID",
]

VMEMORY_4X = [
    "VM",
    "Powerstate",
    "Template",
    "SRM Placeholder",
    "Size MiB",
    "Memory Reservation Locked To Max",
    "Overhead",
    "Max",
    "Consumed",
    "Consumed Overhead",
    "Private",
    "Shared",
    "Swapped",
    "Ballooned",
    "Active",
    "Entitlement",
    "DRS Entitlement",
    "Level",
    "Shares",
    "Reservation",
    "Limit",
    "Hot Add",
    "Annotation",
    "Datacenter",
    "Cluster",
    "Host",
    "Folder",
    "VM ID",
    "VM UUID",
    "VI SDK Server",
    "VI SDK UUID",
]

# The shorter vCPU and vMemory tabs some exports (and hand-built stress files) carry: no VM ID,
# so the join to vInfo falls back to the VM name.
VCPU_SHORT = ["VM", "Powerstate", "Template", "CPUs", "Sockets", "Cores p/s", "Max", "Overall"]
VMEMORY_SHORT = ["VM", "Powerstate", "Template", "Size MiB", "Consumed", "Active", "Ballooned"]

# The other tabs of a full export. Only vInfo is read; the others must not get in the way.
OTHER_TABS = [
    "vCPU",
    "vMemory",
    "vDisk",
    "vPartition",
    "vNetwork",
    "vCD",
    "vUSB",
    "vSnapshot",
    "vTools",
    "vSource",
    "vRP",
    "vCluster",
    "vHost",
    "vHBA",
    "vNIC",
    "vSwitch",
    "vPort",
    "dvSwitch",
    "dvPort",
    "vSC_VMK",
    "vDatastore",
    "vMultiPath",
    "vLicense",
    "vFileInfo",
    "vHealth",
    "vMetaData",
]


@dataclass(frozen=True)
class Vm:
    name: str
    cpus: Any = 4
    memory_mib: Any = 16384
    total_disk_mib: Any = 102400
    provisioned_mib: Any = 118784  # disks plus swap: larger than the disk total on purpose
    in_use_mib: Any = 61440
    power: str = "poweredOn"
    connection: Any = "connected"
    template: Any = "False"
    srm_placeholder: Any = "False"
    os_config: Any = "Microsoft Windows Server 2019 (64-bit)"
    os_tools: Any = "Microsoft Windows Server 2019 (64-bit)"
    annotation: Any = ""
    vcenter: str = "vcenter-a.example.invalid"
    vm_id: Any = "vm-1001"
    sdk_uuid: Any = "11111111-2222-4333-8444-555555555555"
    cpu_max_mhz: Any = 9600  # 4 vCPU at 2,400 MHz
    cpu_overall_mhz: Any = 2400
    mem_size_mib: Any = None  # defaults to memory_mib
    mem_consumed_mib: Any = 8192
    mem_active_mib: Any = 2048


def vinfo_row(vm: Vm, headers: Sequence[str]) -> list[Any]:
    known = {
        "VM": vm.name,
        "Powerstate": vm.power,
        "Connection state": vm.connection,
        "Template": vm.template,
        "SRM Placeholder": vm.srm_placeholder,
        "CPUs": vm.cpus,
        "Memory": vm.memory_mib,
        "Active Memory": 2048,
        "NICs": 1,
        "Disks": 2,
        "Total disk capacity MiB": vm.total_disk_mib,
        "Provisioned MiB": vm.provisioned_mib,
        "Provisioned MB": vm.provisioned_mib,
        "In Use MiB": vm.in_use_mib,
        "In Use MB": vm.in_use_mib,
        "Unshared MiB": vm.in_use_mib,
        "Unshared MB": vm.in_use_mib,
        "Primary IP Address": "192.0.2.10",
        "Network #1": "VM Network",
        "Path": f"[datastore-01] {vm.name}/{vm.name}.vmx",
        "Annotation": vm.annotation,
        "Datacenter": "DC-1",
        "Cluster": "Cluster-1",
        "Host": "esx-01.example.invalid",
        "OS according to the configuration file": vm.os_config,
        "OS according to the VMware Tools": vm.os_tools,
        "VM ID": vm.vm_id,
        "VM UUID": "00000000-0000-4000-8000-000000000000",
        "VI SDK Server": vm.vcenter,
        "VI SDK UUID": vm.sdk_uuid,
        "HW version": "vmx-19",
        "Firmware": "efi",
        "Creation date": "2024/01/15 10:20:30",
    }
    return [known.get(header, "") for header in headers]


def vcpu_row(vm: Vm, headers: Sequence[str]) -> list[Any]:
    known = {
        "VM": vm.name,
        "Powerstate": vm.power,
        "Template": vm.template,
        "SRM Placeholder": vm.srm_placeholder,
        "CPUs": vm.cpus,
        "Sockets": 1,
        "Cores p/s": vm.cpus,
        "Max": vm.cpu_max_mhz,
        "Overall": vm.cpu_overall_mhz,
        "Level": "normal",
        "Shares": 4000,
        "Limit": -1,
        "VM ID": vm.vm_id,
        "VI SDK Server": vm.vcenter,
        "VI SDK UUID": vm.sdk_uuid,
    }
    return [known.get(header, "") for header in headers]


def vmemory_row(vm: Vm, headers: Sequence[str]) -> list[Any]:
    known = {
        "VM": vm.name,
        "Powerstate": vm.power,
        "Template": vm.template,
        "SRM Placeholder": vm.srm_placeholder,
        "Size MiB": vm.memory_mib if vm.mem_size_mib is None else vm.mem_size_mib,
        "Max": vm.memory_mib,
        "Consumed": vm.mem_consumed_mib,
        "Active": vm.mem_active_mib,
        "Ballooned": 0,
        "Swapped": 0,
        "Limit": -1,
        "VM ID": vm.vm_id,
        "VI SDK Server": vm.vcenter,
        "VI SDK UUID": vm.sdk_uuid,
    }
    return [known.get(header, "") for header in headers]


def build_rvtools_workbook(
    vms: Sequence[Vm],
    *,
    headers: Sequence[str] = VINFO_4X,
    other_tabs: Sequence[str] = OTHER_TABS,
    vinfo_position: int = 0,
    other_tab_rows: int = 3,
    hidden_tabs: Sequence[str] = ("vMetaData",),
    vcpu_headers: Sequence[str] = VCPU_4X,
    vmemory_headers: Sequence[str] = VMEMORY_4X,
    tab_vms: Sequence[Vm] | None = None,
) -> bytes:
    """A full export: vInfo plus the other tabs, written with openpyxl's streaming writer.

    `other_tab_rows` rows go into every other tab, so a tab can be made longer than vInfo
    (vPartition and vFileInfo usually are). vCPU and vMemory get one row per VM, as in RVTools,
    or one per entry of `tab_vms` when given.
    """
    workbook = Workbook(write_only=True)
    tabs = list(other_tabs)
    tabs.insert(min(vinfo_position, len(tabs)), "vInfo")
    for title in tabs:
        sheet = workbook.create_sheet(title)
        if title in hidden_tabs:
            sheet.sheet_state = "hidden"
        if title == "vInfo":
            sheet.append(list(headers))
            for vm in vms:
                sheet.append(vinfo_row(vm, headers))
            continue
        if title in ("vCPU", "vMemory"):
            tab_headers = vcpu_headers if title == "vCPU" else vmemory_headers
            build_row = vcpu_row if title == "vCPU" else vmemory_row
            sheet.append(list(tab_headers))
            for vm in vms if tab_vms is None else tab_vms:
                sheet.append(build_row(vm, tab_headers))
            continue
        sheet.append(["VM", "Powerstate", "Template", "Capacity MiB", "VI SDK Server"])
        for number in range(other_tab_rows):
            sheet.append([f"vm-{number:05d}", "poweredOn", "False", 40960, "vcenter-a"])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def vinfo_csv(
    vms: Sequence[Vm],
    *,
    headers: Sequence[str] = VINFO_4X,
    delimiter: str = ",",
    bom: bool = True,
    line_terminator: str = "\r\n",
) -> bytes:
    """The vInfo tab saved as CSV from Excel: BOM, CRLF, quotes only where needed."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=delimiter, lineterminator=line_terminator)
    writer.writerow(headers)
    for vm in vms:
        writer.writerow(["" if value is None else value for value in vinfo_row(vm, headers)])
    return (("\ufeff" if bom else "") + buffer.getvalue()).encode("utf-8")
