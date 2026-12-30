"""The declared layout of every form: labels, help texts, limits and inputs of the fields, their groups and order."""

import csv
from typing import Any

from django import forms as django_forms
from django.core.exceptions import ValidationError
from django.db.models import QuerySet
from django.db.models.fields import BLANK_CHOICE_LABEL
from django.test import SimpleTestCase, TestCase
from ipam.models import IPAddress

from netbox_timing import forms
from netbox_timing.csv_export import IMPORT_FORMS, export_response
from netbox_timing.forms.fields import (
    YES_OR_NO,
    CSVAddressField,
    CSVBooleanField,
    CSVNameField,
    CSVTextInput,
    HexIntegerField,
    ReloadingAPISelect,
    with_empty_choice,
)
from netbox_timing.forms.port import chosen_clock
from netbox_timing.lookup import NameNotFound
from netbox_timing.models import ClockNode
from netbox_timing.tests.base import TimingObjectsMixin
from netbox_timing.views.question_forms import DriftForm, FailureForm

INT32_MAX = 2147483647
CLOCK_DEVICE_HELP = "Name of the device that has the clock; the name has to fit exactly one clock of the domain"

CLOCK_CLASS_HELP = (
    "clockClass planned for normal operation. Under G.8275.1 and G.8275.2: 6 T-GM locked to a PRTC; 7 T-GM in holdover "
    "within specification; 140, 150, 160 T-GM in holdover out of specification, traceable to a category 1, 2 or 3 "
    "frequency source; 135 T-BC in holdover within specification; 165 T-BC in holdover out of specification; 248 T-GM "
    "or T-BC in free run; 255 T-TSC"
)
# The fields that the add and edit form and the CSV import take from the model as they are.
DOMAIN_FIELDS: dict[str, dict[str, Any]] = {
    "name": {
        "label": "Name",
        "help_text": "Unique name of the domain; upper and lower case differ",
        "widget": "TextInput",
        "max_length": 100,
    },
    "domain_number": {
        "label": "Domain number",
        "help_text": "0 to 255; separate networks may use the same number",
        "widget": "NumberInput",
        "min_value": 0,
    },
    "network_limit_ns": {
        "label": "Network limit (ns)",
        "help_text": "Highest time error of the network, only under G.8275.1 and together with the dynamic allowance",
        "widget": "NumberInput",
        "min_value": 0,
    },
    "dynamic_allowance_ns": {
        "label": "Dynamic allowance (ns)",
        "help_text": "Part of the network limit kept for the dynamic time error; smaller than the limit",
        "widget": "NumberInput",
        "min_value": 0,
    },
}
CLOCK_FIELDS: dict[str, dict[str, Any]] = {
    "clock_class": {"label": "Clock class", "help_text": CLOCK_CLASS_HELP, "widget": "NumberInput", "min_value": 0},
    "priority1": {
        "label": "Priority 1",
        "help_text": "0 to 255; the lower value is preferred",
        "widget": "NumberInput",
        "min_value": 0,
    },
    "priority2": {
        "label": "Priority 2",
        "help_text": "0 to 255; the lower value is preferred",
        "widget": "NumberInput",
        "min_value": 0,
    },
    "local_priority": {
        "label": "Local priority",
        "help_text": "1 to 255, used by the clock itself and not transmitted; only under G.8275.1 and G.8275.2",
        "widget": "NumberInput",
        "min_value": 0,
    },
    "holdover_spec": {
        "label": "Holdover specification",
        "help_text": "Free text, for example 1.5 \u00b5s for 4 h",
        "widget": "TextInput",
        "max_length": 200,
    },
}
PORT_FIELDS: dict[str, dict[str, Any]] = {
    "local_priority": {
        "label": "Local priority",
        "help_text": "1 to 255, ranks what is received on this port; only under G.8275.1 and G.8275.2, where an empty "
        "value becomes 128",
        "widget": "NumberInput",
        "min_value": 0,
    },
    "log_announce_interval": {
        "label": "Log announce interval",
        "help_text": "logAnnounceInterval, the base-2 logarithm of the interval in seconds",
        "widget": "NumberInput",
    },
    "log_sync_interval": {
        "label": "Log sync interval",
        "help_text": "logSyncInterval, the base-2 logarithm of the interval in seconds",
        "widget": "NumberInput",
    },
    "log_min_delay_req_interval": {
        "label": "Log minimum delay request interval",
        "help_text": "logMinDelayReqInterval, the base-2 logarithm of the interval in seconds; only with E2E",
        "widget": "NumberInput",
    },
    "log_min_pdelay_req_interval": {
        "label": "Log minimum peer delay request interval",
        "help_text": "logMinPdelayReqInterval, the base-2 logarithm of the interval in seconds; only with P2P",
        "widget": "NumberInput",
    },
    "delay_asymmetry_ns": {
        "label": "Delay asymmetry (ns)",
        "help_text": "The correction configured on the port; positive when the path from the timeTransmitter to the "
        "timeReceiver is the longer one",
        "widget": "NumberInput",
    },
}
SOURCE_FIELDS: dict[str, dict[str, Any]] = {
    "rank": {
        "label": "Rank",
        "help_text": "1 is the primary source, higher ranks are fallbacks; unique for the clock",
        "widget": "NumberInput",
        "min_value": 0,
    },
    "link_time_error_ns": {
        "label": "Link time error (ns)",
        "help_text": "Constant time error left on the link after the asymmetry correction; empty when not known",
        "widget": "NumberInput",
        "min_value": 0,
    },
}

# What each field declares, by form and field. A limit, a parameter or an order that is not listed is not set.
# Fields whose label and input NetBox decides are left out: owner, comments, tags, the description of a row and others.
FIELDS: dict[str, dict[str, dict[str, Any]]] = {
    "ClockNodeBulkEditForm": {
        "description": {"label": "Description", "widget": "TextInput", "max_length": 200},
        "status": {"label": "Status", "widget": "Select"},
        "role": {"label": "Role", "widget": "Select"},
        "slave_only": {"label": "Slave only", "widget": "BulkEditNullBooleanSelect"},
        "primary_reference": {"label": "Primary reference", "widget": "Select"},
        "clock_class": {"label": "Clock class", "widget": "NumberInput", "min_value": 0, "max_value": 255},
        "clock_accuracy": {
            "label": "Clock accuracy",
            "help_text": "clockAccuracy, 0 to 255, in decimal or as 0x00 to 0xFF",
            "widget": "TextInput",
            "min_value": 0,
            "max_value": 255,
            "digits": 2,
        },
        "offset_scaled_log_variance": {
            "label": "Offset scaled log variance",
            "help_text": "offsetScaledLogVariance, 0 to 65535, in decimal or as 0x0000 to 0xFFFF",
            "widget": "TextInput",
            "min_value": 0,
            "max_value": 65535,
            "digits": 4,
        },
        "priority1": {"label": "Priority 1", "widget": "NumberInput", "min_value": 0, "max_value": 255},
        "priority2": {"label": "Priority 2", "widget": "NumberInput", "min_value": 0, "max_value": 255},
        "local_priority": {"label": "Local priority", "widget": "NumberInput", "min_value": 1, "max_value": 255},
        "performance_class": {"label": "Performance class", "widget": "Select"},
        "holdover_spec": {"label": "Holdover specification", "widget": "TextInput", "max_length": 200},
    },
    "ClockNodeFilterForm": {
        "domain_id": {"label": "Domain", "widget": "APISelectMultiple", "rows": "TimingDomain"},
        "device_id": {"label": "Device", "widget": "APISelectMultiple", "rows": "Device"},
        "status": {"label": "Status", "widget": "SelectMultiple"},
        "role": {"label": "Role", "widget": "SelectMultiple"},
        "slave_only": {"label": "Slave only", "widget": "Select"},
        "primary_reference": {"label": "Primary reference", "widget": "SelectMultiple"},
        "performance_class": {"label": "Performance class", "widget": "SelectMultiple"},
    },
    "ClockNodeForm": {
        **CLOCK_FIELDS,
        "status": {
            "label": "Status",
            "help_text": "A clock can be active only when it has a time reference or an active upstream",
            "widget": "Select",
        },
        "role": {
            "label": "Role",
            "help_text": "The type of clock; the profile of the domain decides which roles are possible",
            "widget": "Select",
        },
        "slave_only": {
            "label": "Slave only",
            "help_text": "Only for an ordinary clock; the telecom slave roles are slave only by definition",
            "widget": "CheckboxInput",
        },
        "primary_reference": {
            "label": "Primary reference",
            "help_text": "The clock's own time reference; empty when it follows another PTP clock",
            "widget": "Select",
        },
        "performance_class": {
            "label": "Performance class",
            "help_text": "Class of a telecom boundary, slave or transparent clock; the time-error budget uses "
            "its limit",
            "widget": "Select",
        },
        "device": {
            "label": "Device",
            "help_text": "It cannot change while the clock has ports",
            "widget": "APISelect",
            "selector": True,
            "rows": "Device",
        },
        "domain": {
            "label": "Domain",
            "help_text": "It cannot change while the clock has ports",
            "widget": "APISelect",
            "selector": True,
            "rows": "TimingDomain",
        },
        "clock_accuracy": {
            "label": "Clock accuracy",
            "help_text": "clockAccuracy, 0 to 255, in decimal or as 0x00 to 0xFF",
            "widget": "TextInput",
            "min_value": 0,
            "max_value": 255,
            "digits": 2,
        },
        "offset_scaled_log_variance": {
            "label": "Offset scaled log variance",
            "help_text": "offsetScaledLogVariance, 0 to 65535, in decimal or as 0x0000 to 0xFFFF",
            "widget": "TextInput",
            "min_value": 0,
            "max_value": 65535,
            "digits": 4,
        },
    },
    "ClockNodeImportForm": {
        **CLOCK_FIELDS,
        "domain": {
            "label": "Domain",
            "help_text": "Name of the timing domain",
            "widget": "Select",
            "to_field_name": "name",
            "rows": "TimingDomain",
        },
        "status": {
            "label": "Status",
            "help_text": "Planning state; an empty cell of a new clock means planned",
            "widget": "CSVSelectWidget",
        },
        "role": {"label": "Role", "help_text": "The type of clock", "widget": "CSVSelectWidget"},
        "slave_only": {
            "label": "Slave only",
            "help_text": "true or false; an empty cell of a new clock means false",
            "widget": "CSVTextInput",
        },
        "primary_reference": {
            "label": "Primary reference",
            "help_text": "The clock's own time reference",
            "widget": "CSVSelectWidget",
        },
        "clock_accuracy": {
            "label": "Clock accuracy",
            "help_text": "0 to 255, in decimal or with 0x",
            "widget": "TextInput",
            "min_value": 0,
            "max_value": 255,
            "digits": 2,
        },
        "offset_scaled_log_variance": {
            "label": "Offset scaled log variance",
            "help_text": "0 to 65535, in decimal or with 0x",
            "widget": "TextInput",
            "min_value": 0,
            "max_value": 65535,
            "digits": 4,
        },
        "performance_class": {
            "label": "Performance class",
            "help_text": "Class of a telecom boundary, slave or transparent clock",
            "widget": "CSVSelectWidget",
        },
        "device": {
            "label": "Device",
            "help_text": "Name of the device; only one device may have this name",
            "widget": "TextInput",
            "to_field_name": "name",
            "rows": "Device",
        },
    },
    "TimingDomainBulkEditForm": {
        "description": {"label": "Description", "widget": "TextInput", "max_length": 200},
        "tenant": {"label": "Tenant", "widget": "APISelect", "rows": "Tenant"},
        "profile": {"label": "Profile", "widget": "Select"},
        "domain_number": {"label": "Domain number", "widget": "NumberInput", "min_value": 0, "max_value": 255},
        "transport": {"label": "Transport", "widget": "Select"},
        "delay_mechanism": {"label": "Delay mechanism", "widget": "Select"},
        "network_limit_ns": {
            "label": "Network limit (ns)",
            "widget": "NumberInput",
            "min_value": 1,
            "max_value": INT32_MAX,
        },
        "dynamic_allowance_ns": {
            "label": "Dynamic allowance (ns)",
            "widget": "NumberInput",
            "min_value": 1,
            "max_value": INT32_MAX,
        },
        "synce_option": {"label": "SyncE option", "widget": "Select"},
    },
    "TimingDomainFilterForm": {
        "profile": {"label": "Profile", "widget": "SelectMultiple"},
        "domain_number": {"label": "Domain number", "widget": "NumberInput", "min_value": 0, "max_value": 255},
        "transport": {"label": "Transport", "widget": "SelectMultiple"},
        "delay_mechanism": {"label": "Delay mechanism", "widget": "SelectMultiple"},
        "synce_option": {"label": "SyncE option", "widget": "SelectMultiple"},
        "tenant_id": {"label": "Tenant", "widget": "APISelectMultiple", "null_option": "None", "rows": "Tenant"},
    },
    "TimingDomainForm": {
        **DOMAIN_FIELDS,
        "profile": {
            "label": "Profile",
            "help_text": "The PTP profile; it cannot change while the domain has clocks",
            "widget": "HTMXSelect",
        },
        "transport": {
            "label": "Transport",
            "help_text": "The protocol that carries PTP; it cannot change while the domain has clocks",
            "widget": "Select",
        },
        "delay_mechanism": {
            "label": "Delay mechanism",
            "help_text": "How the path delay is measured; it cannot change while the domain has clocks",
            "widget": "Select",
        },
        "synce_option": {
            "label": "SyncE option",
            "help_text": "G.781 networking option, which decides the quality levels the ports can have",
            "widget": "Select",
        },
    },
    "TimingDomainImportForm": {
        **DOMAIN_FIELDS,
        "tenant": {
            "label": "Tenant",
            "help_text": "Name of the assigned tenant",
            "widget": "Select",
            "to_field_name": "name",
            "rows": "Tenant",
        },
        "profile": {"label": "Profile", "help_text": "PTP profile", "widget": "CSVSelectWidget"},
        "transport": {"label": "Transport", "help_text": "The protocol that carries PTP", "widget": "CSVSelectWidget"},
        "delay_mechanism": {
            "label": "Delay mechanism",
            "help_text": "How the path delay is measured",
            "widget": "CSVSelectWidget",
        },
        "synce_option": {"label": "SyncE option", "help_text": "G.781 networking option", "widget": "CSVSelectWidget"},
    },
    "TimingPortBulkEditForm": {
        "master_only": {"label": "Master only", "widget": "BulkEditNullBooleanSelect"},
        "local_priority": {"label": "Local priority", "widget": "NumberInput", "min_value": 1, "max_value": 255},
        "multicast_address": {"label": "Multicast address", "widget": "Select"},
        "log_announce_interval": {
            "label": "Log announce interval",
            "widget": "NumberInput",
            "min_value": -128,
            "max_value": 127,
        },
        "log_sync_interval": {
            "label": "Log sync interval",
            "widget": "NumberInput",
            "min_value": -128,
            "max_value": 127,
        },
        "log_min_delay_req_interval": {
            "label": "Log minimum delay request interval",
            "widget": "NumberInput",
            "min_value": -128,
            "max_value": 127,
        },
        "log_min_pdelay_req_interval": {
            "label": "Log minimum peer delay request interval",
            "widget": "NumberInput",
            "min_value": -128,
            "max_value": 127,
        },
        "delay_asymmetry_ns": {
            "label": "Delay asymmetry (ns)",
            "widget": "NumberInput",
            "min_value": -INT32_MAX - 1,
            "max_value": INT32_MAX,
        },
        "synce_enabled": {"label": "SyncE enabled", "widget": "BulkEditNullBooleanSelect"},
        "synce_ql_out": {"label": "SyncE quality level sent", "widget": "Select"},
        "synce_ql_in_expected": {"label": "SyncE quality level expected", "widget": "Select"},
    },
    "TimingPortFilterForm": {
        "domain_id": {"label": "Domain", "widget": "APISelectMultiple", "rows": "TimingDomain"},
        "device_id": {"label": "Device", "widget": "APISelectMultiple", "rows": "Device"},
        "clock_id": {
            "label": "Clock",
            "widget": "APISelectMultiple",
            "query_params": {"domain_id": "$domain_id", "device_id": "$device_id"},
            "rows": "ClockNode",
        },
        "interface_id": {
            "label": "Interface",
            "widget": "APISelectMultiple",
            "query_params": {"device_id": "$device_id"},
            "context": {"parent": "device"},
            "rows": "Interface",
        },
        "ip_address_id": {
            "label": "IP address",
            "widget": "APISelectMultiple",
            "null_option": "None",
            "rows": "IPAddress",
        },
        "master_only": {"label": "Master only", "widget": "Select"},
        "multicast_address": {"label": "Multicast address", "widget": "SelectMultiple"},
        "synce_enabled": {"label": "SyncE enabled", "widget": "Select"},
        "synce_ql_out": {"label": "SyncE quality level sent", "widget": "SelectMultiple"},
        "synce_ql_in_expected": {"label": "SyncE quality level expected", "widget": "SelectMultiple"},
    },
    "TimingPortForm": {
        **PORT_FIELDS,
        "multicast_address": {
            "label": "Multicast address",
            "help_text": "Destination address of the PTP messages; only under G.8275.1",
            "widget": "Select",
        },
        "synce_enabled": {
            "label": "SyncE enabled",
            "help_text": "The port takes part in Synchronous Ethernet",
            "widget": "CheckboxInput",
        },
        "synce_ql_out": {
            "label": "SyncE quality level sent",
            "help_text": "The quality level the port is planned to send; a level of the domain's SyncE option",
            "widget": "Select",
        },
        "synce_ql_in_expected": {
            "label": "SyncE quality level expected",
            "help_text": "The lowest quality level the plan accepts on this port; a level of the domain's SyncE option",
            "widget": "Select",
        },
        "clock": {
            "label": "Clock",
            "help_text": "It cannot change while a source uses the port",
            "widget": "ReloadingAPISelect",
            "selector": True,
            "rows": "ClockNode",
            "order_by": ["pk"],
        },
        "interface": {
            "label": "Interface",
            "help_text": "An interface of the clock's device or of a member of its virtual chassis",
            "widget": "APISelect",
            "context": {"parent": "device"},
            "rows": "Interface",
            "order_by": ["pk"],
        },
        "master_only": {
            "label": "Master only",
            "help_text": "Yes when the port only sends time (timeTransmitterOnly), no when it may also receive it",
            "widget": "Select",
        },
        "ip_address": {
            "label": "IP address",
            "help_text": "The address with which the port sends and receives PTP; only for the UDP transports",
            "widget": "APISelect",
            "rows": "IPAddress",
        },
    },
    "TimingPortImportForm": {
        **PORT_FIELDS,
        "master_only": {
            "label": "Master only",
            "help_text": "true when the port only sends time, false when it may also receive it",
            "widget": "CSVTextInput",
        },
        "ip_address": {
            "label": "IP address",
            "help_text": "Address with its prefix length, for example 10.0.0.1/32",
            "widget": "TextInput",
            "to_field_name": "address",
            "rows": "IPAddress",
        },
        "multicast_address": {
            "label": "Multicast address",
            "help_text": "Destination address of the PTP messages",
            "widget": "CSVSelectWidget",
        },
        "synce_enabled": {
            "label": "SyncE enabled",
            "help_text": "true or false; an empty cell of a new port means false",
            "widget": "CSVTextInput",
        },
        "synce_ql_out": {
            "label": "SyncE quality level sent",
            "help_text": "The quality level the port is planned to send",
            "widget": "CSVSelectWidget",
        },
        "synce_ql_in_expected": {
            "label": "SyncE quality level expected",
            "help_text": "The lowest quality level the plan accepts on this port",
            "widget": "CSVSelectWidget",
        },
        "domain": {
            "label": "Domain",
            "help_text": "Name of the timing domain",
            "widget": "Select",
            "to_field_name": "name",
            "rows": "TimingDomain",
        },
        "device": {
            "label": "Device",
            "help_text": CLOCK_DEVICE_HELP,
            "widget": "TextInput",
            "to_field_name": "name",
            "rows": "ClockNode",
        },
        "interface": {
            "label": "Interface",
            "help_text": "Name of the interface, on the device or else on another member of its virtual chassis",
            "widget": "TextInput",
            "to_field_name": "name",
            "rows": "Interface",
        },
    },
    "TimingSourceBulkEditForm": {
        "rank": {"label": "Rank", "widget": "NumberInput", "min_value": 1, "max_value": INT32_MAX},
        "link_time_error_ns": {
            "label": "Link time error (ns)",
            "widget": "NumberInput",
            "min_value": 0,
            "max_value": INT32_MAX,
        },
    },
    "TimingSourceFilterForm": {
        "domain_id": {"label": "Domain", "widget": "APISelectMultiple", "rows": "TimingDomain"},
        "device_id": {"label": "Device", "widget": "APISelectMultiple", "rows": "Device"},
        "clock_id": {
            "label": "Clock",
            "widget": "APISelectMultiple",
            "query_params": {"domain_id": "$domain_id", "device_id": "$device_id"},
            "rows": "ClockNode",
        },
        "port_id": {
            "label": "Receiving port",
            "widget": "APISelectMultiple",
            "query_params": {"clock_id": "$clock_id"},
            "rows": "TimingPort",
        },
        "upstream_id": {
            "label": "Upstream port",
            "widget": "APISelectMultiple",
            "query_params": {"domain_id": "$domain_id"},
            "rows": "TimingPort",
        },
    },
    "TimingSourceForm": {
        **SOURCE_FIELDS,
        "clock": {
            "label": "Clock",
            "help_text": "The clock that receives time; it cannot change",
            "widget": "ReloadingAPISelect",
            "selector": True,
            "rows": "ClockNode",
            "order_by": ["pk"],
        },
        "port": {
            "label": "Receiving port",
            "help_text": "The port of the clock that receives time",
            "widget": "APISelect",
            "rows": "TimingPort",
            "order_by": ["pk"],
        },
        "upstream": {
            "label": "Upstream port",
            "help_text": "The sending port on the next PTP clock towards the grandmaster",
            "widget": "APISelect",
            "rows": "TimingPort",
            "order_by": ["pk"],
        },
    },
    "TimingSourceImportForm": {
        **SOURCE_FIELDS,
        "domain": {
            "label": "Domain",
            "help_text": "Name of the timing domain",
            "widget": "Select",
            "to_field_name": "name",
            "rows": "TimingDomain",
        },
        "device": {
            "label": "Device",
            "help_text": CLOCK_DEVICE_HELP,
            "widget": "TextInput",
            "to_field_name": "name",
            "rows": "ClockNode",
        },
        "interface": {
            "label": "Interface",
            "help_text": "Name of the interface of the receiving port",
            "widget": "TextInput",
            "to_field_name": "name",
            "rows": "TimingPort",
        },
        "upstream_device": {
            "label": "Upstream device",
            "help_text": "Name of the device that has the upstream clock; the name has to fit exactly one clock of the "
            "domain",
            "widget": "TextInput",
            "to_field_name": "name",
            "rows": "ClockNode",
        },
        "upstream_interface": {
            "label": "Upstream interface",
            "help_text": "Name of the interface of the upstream port",
            "widget": "TextInput",
            "to_field_name": "name",
            "rows": "TimingPort",
        },
    },
    "FailureForm": {
        "clock": {"label": "Failed clock", "help_text": "An active clock of this domain", "widget": "Select"}
    },
    "DriftForm": {
        "file": {"label": "File", "help_text": "A JSON file", "widget": "ClearableFileInput"},
        "text": {
            "label": "JSON text",
            "help_text": "The same list as pasted text, in place of a file",
            "widget": "Textarea",
        },
    },
}

# The groups of fields with their headings.
FIELDSETS: dict[str, list[tuple[str | None, list[str]]]] = {
    "ClockNodeBulkEditForm": [
        ("Clock", ["status", "role", "slave_only", "primary_reference", "description"]),
        (
            "PTP attributes",
            ["clock_class", "clock_accuracy", "offset_scaled_log_variance", "priority1", "priority2", "local_priority"],
        ),
        ("Performance", ["performance_class", "holdover_spec"]),
    ],
    "ClockNodeFilterForm": [
        (None, ["q", "filter_id", "tag"]),
        ("Clock", ["domain_id", "device_id", "status", "role", "slave_only", "primary_reference", "performance_class"]),
        ("Ownership", ["owner_group_id", "owner_id"]),
    ],
    "ClockNodeForm": [
        ("Clock", ["device", "domain", "status", "role", "slave_only", "primary_reference", "description", "tags"]),
        (
            "PTP attributes",
            ["clock_class", "clock_accuracy", "offset_scaled_log_variance", "priority1", "priority2", "local_priority"],
        ),
        ("Performance", ["performance_class", "holdover_spec"]),
    ],
    "TimingDomainBulkEditForm": [
        ("Timing domain", ["profile", "domain_number", "transport", "delay_mechanism", "tenant", "description"]),
        ("Time-error budget", ["network_limit_ns", "dynamic_allowance_ns"]),
        ("SyncE", ["synce_option"]),
    ],
    "TimingDomainFilterForm": [
        (None, ["q", "filter_id", "tag"]),
        ("Timing domain", ["profile", "domain_number", "transport", "delay_mechanism", "synce_option"]),
        ("Tenancy", ["tenant_id"]),
        ("Ownership", ["owner_group_id", "owner_id"]),
    ],
    "TimingDomainForm": [
        ("Timing domain", ["name", "profile", "domain_number", "transport", "delay_mechanism", "description", "tags"]),
        ("Time-error budget", ["network_limit_ns", "dynamic_allowance_ns"]),
        ("SyncE", ["synce_option"]),
        ("Tenancy", ["tenant_group", "tenant"]),
    ],
    "TimingPortBulkEditForm": [
        ("Timing port", ["master_only", "local_priority", "multicast_address"]),
        (
            "Messages and delay",
            [
                "log_announce_interval",
                "log_sync_interval",
                "log_min_delay_req_interval",
                "log_min_pdelay_req_interval",
                "delay_asymmetry_ns",
            ],
        ),
        ("SyncE", ["synce_enabled", "synce_ql_out", "synce_ql_in_expected"]),
    ],
    "TimingPortFilterForm": [
        (None, ["q", "filter_id", "tag"]),
        ("Timing port", ["domain_id", "device_id", "clock_id", "interface_id", "master_only"]),
        ("Addressing", ["ip_address_id", "multicast_address"]),
        ("SyncE", ["synce_enabled", "synce_ql_out", "synce_ql_in_expected"]),
    ],
    "TimingPortForm": [
        ("Timing port", ["clock", "interface", "master_only", "local_priority", "tags"]),
        ("Addressing", ["ip_address", "multicast_address"]),
        (
            "Messages and delay",
            [
                "log_announce_interval",
                "log_sync_interval",
                "log_min_delay_req_interval",
                "log_min_pdelay_req_interval",
                "delay_asymmetry_ns",
            ],
        ),
        ("SyncE", ["synce_enabled", "synce_ql_out", "synce_ql_in_expected"]),
    ],
    "TimingSourceBulkEditForm": [("Timing source", ["rank", "link_time_error_ns"])],
    "TimingSourceFilterForm": [
        (None, ["q", "filter_id", "tag"]),
        ("Timing source", ["domain_id", "device_id", "clock_id", "port_id", "upstream_id"]),
    ],
    "TimingSourceForm": [("Timing source", ["clock", "rank", "port", "upstream", "link_time_error_ns", "tags"])],
}

# The fields that a bulk edit can empty.
NULLABLE: dict[str, list[str]] = {
    "ClockNodeBulkEditForm": [
        "primary_reference",
        "clock_class",
        "clock_accuracy",
        "offset_scaled_log_variance",
        "priority1",
        "priority2",
        "local_priority",
        "performance_class",
        "holdover_spec",
        "description",
    ],
    "TimingDomainBulkEditForm": ["tenant", "network_limit_ns", "dynamic_allowance_ns", "synce_option", "description"],
    "TimingPortBulkEditForm": [
        "local_priority",
        "multicast_address",
        "log_announce_interval",
        "log_sync_interval",
        "log_min_delay_req_interval",
        "log_min_pdelay_req_interval",
        "delay_asymmetry_ns",
        "synce_ql_out",
        "synce_ql_in_expected",
    ],
    "TimingSourceBulkEditForm": ["link_time_error_ns"],
}

# The fields of the window that finds a row.
SELECTOR: dict[str, list[str]] = {
    "ClockNodeFilterForm": ["filter_id", "q", "domain_id", "device_id"],
    "TimingDomainFilterForm": ["filter_id", "q", "profile", "domain_number"],
    "TimingPortFilterForm": ["filter_id", "q", "domain_id", "device_id"],
    "TimingSourceFilterForm": ["filter_id", "q", "domain_id", "device_id"],
}

# The columns of the CSV import.
COLUMN_ORDER: dict[str, list[str]] = {
    "ClockNodeImportForm": [
        "domain",
        "device",
        "status",
        "role",
        "slave_only",
        "primary_reference",
        "clock_class",
        "clock_accuracy",
        "offset_scaled_log_variance",
        "priority1",
        "priority2",
        "local_priority",
        "performance_class",
        "holdover_spec",
        "description",
        "comments",
        "owner",
        "tags",
    ],
    "TimingDomainImportForm": [
        "name",
        "tenant",
        "profile",
        "domain_number",
        "transport",
        "delay_mechanism",
        "network_limit_ns",
        "dynamic_allowance_ns",
        "synce_option",
        "description",
        "comments",
        "owner",
        "tags",
    ],
    "TimingPortImportForm": [
        "domain",
        "device",
        "interface",
        "master_only",
        "local_priority",
        "ip_address",
        "multicast_address",
        "log_announce_interval",
        "log_sync_interval",
        "log_min_delay_req_interval",
        "log_min_pdelay_req_interval",
        "delay_asymmetry_ns",
        "synce_enabled",
        "synce_ql_out",
        "synce_ql_in_expected",
        "tags",
    ],
    "TimingSourceImportForm": [
        "domain",
        "device",
        "rank",
        "interface",
        "upstream_device",
        "upstream_interface",
        "link_time_error_ns",
        "tags",
    ],
}
# The columns that the import finds by name on its own, so that they are not written like the others.
FOUND_BY_NAME = {
    "ClockNodeImportForm": {"device"},
    "TimingDomainImportForm": set(),
    "TimingPortImportForm": {"domain", "device", "interface"},
    "TimingSourceImportForm": {"domain", "device", "interface", "upstream_device", "upstream_interface"},
}
# The fields that the add and edit forms write.
WRITTEN: dict[str, list[str]] = {
    "ClockNodeForm": [
        "device",
        "domain",
        "status",
        "role",
        "slave_only",
        "primary_reference",
        "clock_class",
        "clock_accuracy",
        "offset_scaled_log_variance",
        "priority1",
        "priority2",
        "local_priority",
        "performance_class",
        "holdover_spec",
        "description",
        "comments",
        "owner",
        "tags",
    ],
    "TimingDomainForm": [
        "name",
        "tenant",
        "profile",
        "domain_number",
        "transport",
        "delay_mechanism",
        "network_limit_ns",
        "dynamic_allowance_ns",
        "synce_option",
        "description",
        "comments",
        "owner",
        "tags",
    ],
    "TimingPortForm": [
        "clock",
        "interface",
        "master_only",
        "local_priority",
        "ip_address",
        "multicast_address",
        "log_announce_interval",
        "log_sync_interval",
        "log_min_delay_req_interval",
        "log_min_pdelay_req_interval",
        "delay_asymmetry_ns",
        "synce_enabled",
        "synce_ql_out",
        "synce_ql_in_expected",
        "tags",
    ],
    "TimingSourceForm": ["clock", "rank", "port", "upstream", "link_time_error_ns", "tags"],
}


def form_class(name: str) -> Any:
    """Return a form of the plugin by the name of its class."""
    return {"DriftForm": DriftForm, "FailureForm": FailureForm}.get(name) or getattr(forms, name)


def netbox_fields(form: Any) -> set[str]:
    """Return the names of the fields that a form inherits from the classes of NetBox."""
    bases = [base for base in form.__mro__ if not base.__module__.startswith("netbox_timing.")]
    return {field for base in bases for field in getattr(base, "base_fields", {})}


def described(field: django_forms.Field) -> dict[str, Any]:
    """Return what a field declares in the words of ``FIELDS``, without what is not set."""
    facts: dict[str, Any] = {"label": str(field.label), "help_text": str(field.help_text)}
    facts["widget"] = type(field.widget).__name__
    for name in ("min_value", "max_value", "max_length", "digits", "to_field_name"):
        facts[name] = getattr(field, name, None)
    for name in ("query_params", "context", "selector", "null_option"):
        facts[name] = getattr(field, name, None) or None
    rows = getattr(field, "queryset", None)
    if isinstance(rows, QuerySet):
        facts["rows"] = rows.model.__name__
        facts["order_by"] = ["pk"] if rows.query.order_by == ("pk",) else None
    return {name: value for name, value in facts.items() if value is not None and value != ""}


class FormLayoutTest(TestCase):
    """What the forms declare for the pages."""

    maxDiff = None

    def test_fields(self) -> None:
        """Every field of the plugin has its label, its help text, its input, its limits and its choice of rows."""
        self.assertEqual({name for name in FIELDS if name not in ("DriftForm", "FailureForm")}, set(forms.__all__))
        for name, expected in FIELDS.items():
            fields = form_class(name).base_fields
            with self.subTest(form=name):
                # NetBox labels the filter for tags, and its base class of the models brings the other two.
                others = fields.keys() - expected.keys() - netbox_fields(form_class(name))
                self.assertLessEqual(others, {"tag"} if name.endswith("FilterForm") else {"description", "comments"})
            for field, facts in expected.items():
                with self.subTest(form=name, field=field):
                    self.assertEqual(described(fields[field]), facts)

    def test_optional_fields(self) -> None:
        """A bulk edit changes only what is filled in, and a filter narrows only by what is filled in."""
        for name, expected in FIELDS.items():
            if name.endswith(("BulkEditForm", "FilterForm")):
                with self.subTest(form=name):
                    fields = form_class(name).base_fields
                    self.assertEqual([field for field in expected if fields[field].required], [])

    def test_fieldsets(self) -> None:
        """The fields stand in their groups, each with its heading."""
        for name, expected in FIELDSETS.items():
            with self.subTest(form=name):
                groups = [(group.name and str(group.name), list(group.items)) for group in form_class(name).fieldsets]
                self.assertEqual(groups, expected)
                shown = {field for _heading, items in expected for field in items}
                self.assertLessEqual(shown, form_class(name).base_fields.keys())

    def test_nullable_fields(self) -> None:
        """A bulk edit can empty exactly these fields."""
        for name, expected in NULLABLE.items():
            with self.subTest(form=name):
                self.assertEqual(list(form_class(name).nullable_fields), expected)

    def test_selector_fields(self) -> None:
        """The window that finds a row for another form asks for these fields."""
        for name, expected in SELECTOR.items():
            with self.subTest(form=name):
                self.assertEqual(list(form_class(name).selector_fields), expected)

    def test_import_columns(self) -> None:
        """The import page and the file of the export for import have the same columns in the same order.

        A field that only a class of NetBox brings, such as the ID or the changelog message, does not count.
        """
        for model, form in IMPORT_FORMS.items():
            expected = COLUMN_ORDER[form.__name__]
            file = export_response(model._default_manager.none()).content.decode()
            for place, columns in (("page", list(form().fields)), ("file", next(csv.reader([file])))):
                with self.subTest(form=form.__name__, place=place):
                    left_out = netbox_fields(form) - set(expected)
                    self.assertEqual([column for column in columns if column not in left_out], expected)

    def test_written_fields(self) -> None:
        """What the user enters in these fields is stored in the row."""
        read = {
            name: [column for column in columns if column not in FOUND_BY_NAME[name]]
            for name, columns in COLUMN_ORDER.items()
        }
        for name, expected in {**WRITTEN, **read}.items():
            with self.subTest(form=name):
                self.assertEqual(list(form_class(name)._meta.fields), expected)

    def test_missing_name_of_a_domain(self) -> None:
        """A row without the name of the domain is refused in words that explain an exported file."""
        self.assertEqual(
            forms.TimingDomainImportForm({}).errors["name"],
            [
                "Enter the name of the domain. The export for import leaves this cell empty when another value "
                "of the row could not be written."
            ],
        )

    def test_messages_of_the_rules_stand_at_the_columns(self) -> None:
        """A message about the clock stands at the column that names it; one about no field stands above the row."""
        expected: dict[str, dict[str, str]] = {
            "TimingPortImportForm": {"clock": "device", "interface": "interface", "master_only": "master_only"},
            "TimingSourceImportForm": {
                "clock": "device",
                "rank": "rank",
                "port": "interface",
                "upstream": "upstream_interface",
            },
        }
        for name, columns in expected.items():
            with self.subTest(form=name):
                form = form_class(name)({})
                before = {column: len(messages) for column, messages in form.errors.items()}
                form._update_errors(ValidationError({field: [f"About {field}."] for field in columns}))
                form._update_errors(ValidationError("About the row."))
                added = {column: list(messages)[before.get(column, 0) :] for column, messages in form.errors.items()}
                self.assertEqual(
                    {column: messages for column, messages in added.items() if messages},
                    {
                        **{column: [f"About {field}."] for field, column in columns.items()},
                        "__all__": ["About the row."],
                    },
                )

    def test_pasted_text_input(self) -> None:
        """The text of the drift check is typed in twelve lines of a font with equal widths, without a spell check."""
        html = str(DriftForm()["text"])
        for attribute in ('rows="12"', 'class="form-control font-monospace"', 'spellcheck="false"'):
            self.assertIn(attribute, html)


class SharedFieldTest(SimpleTestCase):
    """What the fields that several forms share accept, refuse and show."""

    def refusal(self, field: django_forms.Field, value: Any) -> tuple[str, list[str]]:
        """Return the code and the messages with which a field refuses a value."""
        with self.assertRaises(ValidationError) as caught:
            field.clean(value)
        return caught.exception.error_list[0].code, caught.exception.messages

    def test_empty_choice(self) -> None:
        """The empty choice stands first, and yes or no are sent as words."""
        self.assertEqual(with_empty_choice([("a", "A")]), (("", BLANK_CHOICE_LABEL), ("a", "A")))
        self.assertEqual(
            [(value, str(label)) for value, label in YES_OR_NO],
            [("", str(BLANK_CHOICE_LABEL)), ("True", "Yes"), ("False", "No")],
        )

    def test_reloading_selection(self) -> None:
        """A change sends the fields of the form to the same page and replaces them by the answer."""
        self.assertEqual(
            {name: value for name, value in ReloadingAPISelect().attrs.items() if name.startswith("hx-")},
            {"hx-get": ".", "hx-include": "#form_fields", "hx-target": "#form_fields"},
        )

    def test_hexadecimal_number(self) -> None:
        """A number is read in decimal or with ``0x``, with spaces around it, from 0 to the highest of its digits."""
        field = HexIntegerField(digits=2, required=False)
        accepted = {"33": 33, "0x21": 33, "0XfF": 255, " 0x21 ": 33, " 7 ": 7, "0": 0, "255": 255, 12: 12}
        for value, number in accepted.items():
            with self.subTest(value=value):
                self.assertEqual(field.clean(value), number)
        for value in ("", None, "  "):
            with self.subTest(value=value):
                self.assertIsNone(field.clean(value))
        invalid = "Enter a whole number in decimal or with 0x, for example 33 or 0x21."
        for value in ("33.0", "+33", "1_0", "\u0663", "0x", "0xG1", "x21", "21h", "-0", "--1"):
            with self.subTest(value=value):
                self.assertEqual(self.refusal(field, value), ("invalid", [invalid]))
        highest = "Ensure this value is less than or equal to 255."
        for value in ("256", "0x100"):
            with self.subTest(value=value):
                self.assertEqual(self.refusal(field, value), ("max_value", [highest]))
        lowest = "Ensure this value is greater than or equal to 0."
        self.assertEqual(self.refusal(field, "-1"), ("min_value", [lowest]))
        self.assertEqual(HexIntegerField(digits=4).clean("0xFFFF"), 65535)

    def test_hexadecimal_number_shown(self) -> None:
        """A stored number is shown with all its digits, and a typed text as it is."""
        field = HexIntegerField(digits=4)
        self.assertEqual(
            [field.prepare_value(value) for value in (33, 0, "33", None)], ["0x0021", "0x0000", "33", None]
        )

    def test_yes_or_no_of_a_file(self) -> None:
        """Three words stand for yes and three for no, in any case; another text is refused and named."""
        field = CSVBooleanField(required=False)
        for texts, expected in ((("true", "YES", " 1 "), True), (("False", "no", "0"), False), (("", " ", None), None)):
            for text in texts:
                with self.subTest(text=text):
                    self.assertIs(field.clean(text), expected)
        self.assertEqual(self.refusal(field, "Maybe"), ("invalid", ["Maybe is neither true nor false."]))

    def test_empty_cell(self) -> None:
        """An empty cell counts as a missing column."""
        widget = CSVTextInput()
        for data, omitted in (({}, True), ({"a": None}, True), ({"a": ""}, True), ({"a": "0"}, False)):
            with self.subTest(data=data):
                self.assertIs(widget.value_omitted_from_data(data, {}, "a"), omitted)

    def test_name_of_a_file(self) -> None:
        """A name is searched among the given rows; an unknown one and another accessor are refused."""
        rows = ClockNode.objects.all()
        field = CSVNameField(queryset=rows)
        self.assertEqual(field.clean(" eth0 "), "eth0")
        self.assertEqual(self.refusal(field, "")[0], "required")
        self.assertEqual(field.resolve(lambda name, given: (name, given is rows), "eth0"), ("eth0", True))

        def nothing(name: str, given: QuerySet) -> ClockNode:
            """Find no row."""
            raise NameNotFound(name)

        with self.assertRaises(ValidationError) as caught:
            field.resolve(nothing, "eth0")
        self.assertEqual((caught.exception.code, caught.exception.messages), ("not_found", ["Object not found: eth0"]))
        field.to_field_name = "id"
        self.assertEqual(self.refusal(field, "5"), ("accessor", ["This column takes a name; id cannot be used here."]))


class ChosenClockTest(TimingObjectsMixin, TestCase):
    """Which clock a port or source form works with."""

    def test_chosen_clock(self) -> None:
        """The clock is given as a row or by its ID, first with the form and later by what is sent."""
        clock = self.make_clock(self.make_domain("Metro"), "Clock", "t-bc")
        for given in (clock, clock.pk, str(clock.pk)):
            with self.subTest(given=type(given)):
                self.assertEqual(chosen_clock(forms.TimingPortForm(initial={"clock": given})), clock)
        self.assertEqual(chosen_clock(forms.TimingPortForm({"clock": str(clock.pk)})), clock)
        for given in (None, "", "x"):
            with self.subTest(given=given):
                self.assertIsNone(chosen_clock(forms.TimingPortForm(initial={"clock": given})))


class DomainOfferTest(TimingObjectsMixin, TestCase):
    """What the form of a domain offers for the profile it is opened or loaded again with."""

    @staticmethod
    def offer(form: Any) -> tuple[Any, Any, Any]:
        """Return the domain number and the two limits that the form shows at first."""
        return tuple(form.initial.get(name) for name in ("domain_number", "network_limit_ns", "dynamic_allowance_ns"))

    def test_new_domain(self) -> None:
        """An empty number and empty limits are filled for the profile, and what the user has chosen stays."""
        limits = {"network_limit_ns": 1100, "dynamic_allowance_ns": 200}
        cases: list[tuple[dict[str, Any], tuple[Any, Any, Any]]] = [
            ({"profile": "g8275-1"}, (24, 1100, 200)),
            ({"profile": "g8275-1", "domain_number": "", "network_limit_ns": 600}, (24, 600, None)),
            ({"profile": "g8275-2", "domain_number": " 24 ", **limits}, (44, None, None)),
            ({"profile": "g8275-2", "domain_number": "30", "network_limit_ns": 1100}, ("30", 1100, None)),
            ({"profile": "enterprise"}, (None, None, None)),
            ({"profile": "unknown", "domain_number": "24"}, ("24", None, None)),
            ({"profile": ["g8275-1", "g8275-2"]}, (None, None, None)),
            (limits, (None, 1100, 200)),
        ]
        for initial, expected in cases:
            with self.subTest(initial=initial):
                self.assertEqual(self.offer(forms.TimingDomainForm(initial=initial)), expected)

    def test_text_that_is_not_a_default_number(self) -> None:
        """A text of the address that is no default number is a value of its own, also the word None."""
        for text in ("None", "7"):
            with self.subTest(text=text):
                form = forms.TimingDomainForm(initial={"profile": "g8275-1", "domain_number": text})
                self.assertEqual(form.initial["domain_number"], text)

    def test_stored_and_sent_domain(self) -> None:
        """The limits are offered for a new domain only, and nothing is offered in place of what was sent."""
        domain = self.make_domain("Metro", "enterprise", domain_number=44)
        form = forms.TimingDomainForm(instance=domain, initial={"profile": "g8275-1"})
        self.assertEqual(self.offer(form), (24, None, None))
        form = forms.TimingDomainForm({"name": "Metro"}, initial={"profile": "g8275-1"})
        self.assertEqual(self.offer(form), (None, None, None))

    def test_profile_loads_the_form_again(self) -> None:
        """A change of the profile sends the fields of the form and replaces them by the answer."""
        attributes = forms.TimingDomainForm().fields["profile"].widget.attrs
        self.assertEqual(
            {name: value for name, value in attributes.items() if name.startswith("hx-")},
            {"hx-get": ".", "hx-include": "#form_fields", "hx-target": "#form_fields"},
        )


class AddressFieldTest(TimingObjectsMixin, TestCase):
    """How a CSV file names an IP address."""

    def test_address_of_a_file(self) -> None:
        """An address is found by its value with prefix length, when it is unique among those the user may view."""
        found = self.make_address(None, "10.0.0.1/32")
        for _number in range(2):
            self.make_address(None, "10.0.0.2/32")
        field = CSVAddressField(required=False)
        self.assertEqual(field.clean(" 10.0.0.1/32 "), found)
        for value in ("", None):
            self.assertIsNone(field.clean(value))
        self.assertIsInstance(field.widget, django_forms.TextInput)
        refused = {
            "10.0.0.2/32": ("ambiguous", "Several IP addresses are 10.0.0.2/32."),
            "10.0.0.1/24": ("not_found", "Object not found: 10.0.0.1/24"),
        }
        for value, (code, message) in refused.items():
            with self.subTest(value=value), self.assertRaises(ValidationError) as caught:
                field.clean(value)
            self.assertEqual((caught.exception.code, caught.exception.messages), (code, [message]))
        with self.assertRaises(ValidationError):
            field.clean("10.0.0.1 and more")
        field.queryset = IPAddress.objects.exclude(pk=found.pk)
        with self.assertRaises(ValidationError) as caught:
            field.clean("10.0.0.1/32")
        self.assertEqual(caught.exception.code, "not_found")
        field.to_field_name = "id"
        with self.assertRaises(ValidationError) as caught:
            field.clean("5")
        self.assertEqual(
            (caught.exception.code, caught.exception.messages),
            ("accessor", ["This column takes an address; id cannot be used here."]),
        )
