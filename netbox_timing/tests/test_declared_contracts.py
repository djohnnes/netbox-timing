"""Declared contracts of netbox_timing: fields, forms, serializers, tables and filters as literals, checked live."""

from typing import Any

from django.apps import apps
from django.db.models import Model
from django.test import TestCase

from netbox_timing import filtersets, forms, tables
from netbox_timing.api import serializers

UNPINNED_FIELD_TYPES = [
    "ManyToOneRel",
    "ManyToManyRel",
    "OneToOneRel",
    "GenericRelation",
    "GenericForeignKey",
    "AutoField",
    "BigAutoField",
    "TaggableManager",
]
MODEL_FIELDS = {
    "ClockNode": {
        "device": {
            "type": "ForeignKey",
            "blank": False,
            "null": False,
            "related": "dcim.device",
            "on_delete": "PROTECT",
        },
        "domain": {
            "type": "ForeignKey",
            "blank": False,
            "null": False,
            "related": "netbox_timing.timingdomain",
            "on_delete": "PROTECT",
        },
        "status": {
            "type": "CharField",
            "blank": False,
            "null": False,
            "max_length": 30,
            "default": "planned",
            "choices": ["planned", "active", "decommissioning"],
        },
        "role": {
            "type": "CharField",
            "blank": False,
            "null": False,
            "max_length": 30,
            "choices": [
                "t-gm",
                "t-bc",
                "t-tsc",
                "t-tc",
                "t-bc-p",
                "t-bc-a",
                "t-tsc-p",
                "t-tsc-a",
                "packet-master",
                "packet-slave",
                "grandmaster",
                "ordinary",
                "boundary",
                "transparent",
            ],
        },
        "slave_only": {"type": "BooleanField", "blank": False, "null": False, "default": False},
        "primary_reference": {
            "type": "CharField",
            "blank": True,
            "null": True,
            "max_length": 30,
            "choices": ["prtc-a", "prtc-b", "eprtc", "gnss", "other"],
        },
        "clock_class": {"type": "PositiveSmallIntegerField", "blank": True, "null": True},
        "clock_accuracy": {"type": "PositiveSmallIntegerField", "blank": True, "null": True},
        "offset_scaled_log_variance": {"type": "PositiveIntegerField", "blank": True, "null": True},
        "priority1": {"type": "PositiveSmallIntegerField", "blank": True, "null": True},
        "priority2": {"type": "PositiveSmallIntegerField", "blank": True, "null": True},
        "local_priority": {"type": "PositiveSmallIntegerField", "blank": True, "null": True},
        "performance_class": {
            "type": "CharField",
            "blank": True,
            "null": True,
            "max_length": 1,
            "choices": ["A", "B", "C", "D"],
        },
        "holdover_spec": {"type": "CharField", "blank": True, "null": False, "max_length": 200},
    },
    "TimingDomain": {
        "name": {"type": "CharField", "blank": False, "null": False, "max_length": 100},
        "tenant": {
            "type": "ForeignKey",
            "blank": True,
            "null": True,
            "related": "tenancy.tenant",
            "on_delete": "PROTECT",
        },
        "profile": {
            "type": "CharField",
            "blank": False,
            "null": False,
            "max_length": 30,
            "choices": [
                "g8275-1",
                "g8275-2",
                "g8265-1",
                "enterprise",
                "ieee1588-e2e",
                "ieee1588-p2p",
                "ieee1588-ha",
                "smpte-2059-2",
                "ieee-c37-238",
                "ieee-802-1as",
            ],
        },
        "domain_number": {"type": "PositiveSmallIntegerField", "blank": False, "null": False},
        "transport": {
            "type": "CharField",
            "blank": False,
            "null": False,
            "max_length": 30,
            "choices": ["ethernet", "udp-ipv4", "udp-ipv6"],
        },
        "delay_mechanism": {
            "type": "CharField",
            "blank": False,
            "null": False,
            "max_length": 30,
            "choices": ["e2e", "p2p"],
        },
        "network_limit_ns": {"type": "PositiveIntegerField", "blank": True, "null": True},
        "dynamic_allowance_ns": {"type": "PositiveIntegerField", "blank": True, "null": True},
        "synce_option": {
            "type": "CharField",
            "blank": True,
            "null": True,
            "max_length": 30,
            "choices": ["option-1", "option-2"],
        },
    },
    "TimingPort": {
        "clock": {
            "type": "ForeignKey",
            "blank": False,
            "null": False,
            "related": "netbox_timing.clocknode",
            "on_delete": "CASCADE",
        },
        "interface": {
            "type": "ForeignKey",
            "blank": False,
            "null": False,
            "related": "dcim.interface",
            "on_delete": "PROTECT",
        },
        "master_only": {"type": "BooleanField", "blank": False, "null": False},
        "local_priority": {"type": "PositiveSmallIntegerField", "blank": True, "null": True},
        "ip_address": {
            "type": "ForeignKey",
            "blank": True,
            "null": True,
            "related": "ipam.ipaddress",
            "on_delete": "PROTECT",
        },
        "multicast_address": {
            "type": "CharField",
            "blank": True,
            "null": True,
            "max_length": 17,
            "choices": ["01-80-C2-00-00-0E", "01-1B-19-00-00-00"],
        },
        "log_announce_interval": {"type": "SmallIntegerField", "blank": True, "null": True},
        "log_sync_interval": {"type": "SmallIntegerField", "blank": True, "null": True},
        "log_min_delay_req_interval": {"type": "SmallIntegerField", "blank": True, "null": True},
        "log_min_pdelay_req_interval": {"type": "SmallIntegerField", "blank": True, "null": True},
        "delay_asymmetry_ns": {"type": "IntegerField", "blank": True, "null": True},
        "synce_enabled": {"type": "BooleanField", "blank": False, "null": False, "default": False},
        "synce_ql_out": {
            "type": "CharField",
            "blank": True,
            "null": True,
            "max_length": 30,
            "choices": [
                "eprtc",
                "prtc",
                "eprc",
                "prc",
                "ssu-a",
                "ssu-b",
                "esec",
                "sec",
                "dnu",
                "prs",
                "stu",
                "st2",
                "tnc",
                "st3e",
                "st3",
                "smc",
                "prov",
                "dus",
            ],
        },
        "synce_ql_in_expected": {
            "type": "CharField",
            "blank": True,
            "null": True,
            "max_length": 30,
            "choices": [
                "eprtc",
                "prtc",
                "eprc",
                "prc",
                "ssu-a",
                "ssu-b",
                "esec",
                "sec",
                "dnu",
                "prs",
                "stu",
                "st2",
                "tnc",
                "st3e",
                "st3",
                "smc",
                "prov",
                "dus",
            ],
        },
    },
    "TimingSource": {
        "clock": {
            "type": "ForeignKey",
            "blank": False,
            "null": False,
            "related": "netbox_timing.clocknode",
            "on_delete": "CASCADE",
        },
        "rank": {"type": "PositiveIntegerField", "blank": False, "null": False},
        "port": {
            "type": "ForeignKey",
            "blank": False,
            "null": False,
            "related": "netbox_timing.timingport",
            "on_delete": "CASCADE",
        },
        "upstream": {
            "type": "ForeignKey",
            "blank": False,
            "null": False,
            "related": "netbox_timing.timingport",
            "on_delete": "PROTECT",
        },
        "link_time_error_ns": {"type": "PositiveIntegerField", "blank": True, "null": True},
    },
}
FORM_FIELDS = {
    "ClockNodeBulkEditForm": {
        "status": {"type": "ChoiceField", "required": False},
        "role": {"type": "ChoiceField", "required": False},
        "slave_only": {"type": "NullBooleanField", "required": False},
        "primary_reference": {"type": "ChoiceField", "required": False},
        "clock_class": {"type": "IntegerField", "required": False},
        "clock_accuracy": {"type": "HexIntegerField", "required": False},
        "offset_scaled_log_variance": {"type": "HexIntegerField", "required": False},
        "priority1": {"type": "IntegerField", "required": False},
        "priority2": {"type": "IntegerField", "required": False},
        "local_priority": {"type": "IntegerField", "required": False},
        "performance_class": {"type": "ChoiceField", "required": False},
        "holdover_spec": {"type": "CharField", "required": False},
    },
    "ClockNodeFilterForm": {
        "domain_id": {"type": "DynamicModelMultipleChoiceField", "required": False},
        "device_id": {"type": "DynamicModelMultipleChoiceField", "required": False},
        "status": {"type": "MultipleChoiceField", "required": False},
        "role": {"type": "MultipleChoiceField", "required": False},
        "slave_only": {"type": "NullBooleanField", "required": False},
        "primary_reference": {"type": "MultipleChoiceField", "required": False},
        "performance_class": {"type": "MultipleChoiceField", "required": False},
        "tag": {"type": "TagFilterField", "required": False},
    },
    "ClockNodeForm": {
        "device": {"type": "DynamicModelChoiceField", "required": True},
        "domain": {"type": "DynamicModelChoiceField", "required": True},
        "status": {"type": "TypedChoiceField", "required": True},
        "role": {"type": "TypedChoiceField", "required": True},
        "slave_only": {"type": "BooleanField", "required": False},
        "primary_reference": {"type": "TypedChoiceField", "required": False},
        "clock_class": {"type": "IntegerField", "required": False},
        "clock_accuracy": {"type": "HexIntegerField", "required": False},
        "offset_scaled_log_variance": {"type": "HexIntegerField", "required": False},
        "priority1": {"type": "IntegerField", "required": False},
        "priority2": {"type": "IntegerField", "required": False},
        "local_priority": {"type": "IntegerField", "required": False},
        "performance_class": {"type": "TypedChoiceField", "required": False},
        "holdover_spec": {"type": "CharField", "required": False},
        "description": {"type": "CharField", "required": False},
    },
    "ClockNodeImportForm": {
        "domain": {"type": "CSVModelChoiceField", "required": True},
        "status": {"type": "CSVChoiceField", "required": False},
        "role": {"type": "CSVChoiceField", "required": True},
        "slave_only": {"type": "CSVBooleanField", "required": False},
        "primary_reference": {"type": "CSVChoiceField", "required": False},
        "clock_class": {"type": "IntegerField", "required": False},
        "clock_accuracy": {"type": "HexIntegerField", "required": False},
        "offset_scaled_log_variance": {"type": "HexIntegerField", "required": False},
        "priority1": {"type": "IntegerField", "required": False},
        "priority2": {"type": "IntegerField", "required": False},
        "local_priority": {"type": "IntegerField", "required": False},
        "performance_class": {"type": "CSVChoiceField", "required": False},
        "holdover_spec": {"type": "CharField", "required": False},
        "description": {"type": "CharField", "required": False},
        "comments": {"type": "CharField", "required": False},
        "device": {"type": "CSVNameField", "required": True},
    },
    "TimingDomainBulkEditForm": {
        "tenant": {"type": "DynamicModelChoiceField", "required": False},
        "profile": {"type": "ChoiceField", "required": False},
        "domain_number": {"type": "IntegerField", "required": False},
        "transport": {"type": "ChoiceField", "required": False},
        "delay_mechanism": {"type": "ChoiceField", "required": False},
        "network_limit_ns": {"type": "IntegerField", "required": False},
        "dynamic_allowance_ns": {"type": "IntegerField", "required": False},
        "synce_option": {"type": "ChoiceField", "required": False},
    },
    "TimingDomainFilterForm": {
        "profile": {"type": "MultipleChoiceField", "required": False},
        "domain_number": {"type": "IntegerField", "required": False},
        "transport": {"type": "MultipleChoiceField", "required": False},
        "delay_mechanism": {"type": "MultipleChoiceField", "required": False},
        "synce_option": {"type": "MultipleChoiceField", "required": False},
        "tenant_id": {"type": "DynamicModelMultipleChoiceField", "required": False},
        "tag": {"type": "TagFilterField", "required": False},
    },
    "TimingDomainForm": {
        "name": {"type": "CharField", "required": True},
        "profile": {"type": "TypedChoiceField", "required": True},
        "domain_number": {"type": "IntegerField", "required": True},
        "transport": {"type": "TypedChoiceField", "required": True},
        "delay_mechanism": {"type": "TypedChoiceField", "required": True},
        "network_limit_ns": {"type": "IntegerField", "required": False},
        "dynamic_allowance_ns": {"type": "IntegerField", "required": False},
        "synce_option": {"type": "TypedChoiceField", "required": False},
        "description": {"type": "CharField", "required": False},
    },
    "TimingDomainImportForm": {
        "name": {"type": "CharField", "required": True},
        "tenant": {"type": "CSVModelChoiceField", "required": False},
        "profile": {"type": "CSVChoiceField", "required": True},
        "domain_number": {"type": "IntegerField", "required": True},
        "transport": {"type": "CSVChoiceField", "required": True},
        "delay_mechanism": {"type": "CSVChoiceField", "required": True},
        "network_limit_ns": {"type": "IntegerField", "required": False},
        "dynamic_allowance_ns": {"type": "IntegerField", "required": False},
        "synce_option": {"type": "CSVChoiceField", "required": False},
        "description": {"type": "CharField", "required": False},
        "comments": {"type": "CharField", "required": False},
    },
    "TimingPortBulkEditForm": {
        "master_only": {"type": "NullBooleanField", "required": False},
        "local_priority": {"type": "IntegerField", "required": False},
        "multicast_address": {"type": "ChoiceField", "required": False},
        "log_announce_interval": {"type": "IntegerField", "required": False},
        "log_sync_interval": {"type": "IntegerField", "required": False},
        "log_min_delay_req_interval": {"type": "IntegerField", "required": False},
        "log_min_pdelay_req_interval": {"type": "IntegerField", "required": False},
        "delay_asymmetry_ns": {"type": "IntegerField", "required": False},
        "synce_enabled": {"type": "NullBooleanField", "required": False},
        "synce_ql_out": {"type": "ChoiceField", "required": False},
        "synce_ql_in_expected": {"type": "ChoiceField", "required": False},
    },
    "TimingPortFilterForm": {
        "domain_id": {"type": "DynamicModelMultipleChoiceField", "required": False},
        "device_id": {"type": "DynamicModelMultipleChoiceField", "required": False},
        "clock_id": {"type": "DynamicModelMultipleChoiceField", "required": False},
        "interface_id": {"type": "DynamicModelMultipleChoiceField", "required": False},
        "ip_address_id": {"type": "DynamicModelMultipleChoiceField", "required": False},
        "master_only": {"type": "NullBooleanField", "required": False},
        "multicast_address": {"type": "MultipleChoiceField", "required": False},
        "synce_enabled": {"type": "NullBooleanField", "required": False},
        "synce_ql_out": {"type": "MultipleChoiceField", "required": False},
        "synce_ql_in_expected": {"type": "MultipleChoiceField", "required": False},
        "tag": {"type": "TagFilterField", "required": False},
    },
    "TimingPortForm": {
        "clock": {"type": "DynamicModelChoiceField", "required": True},
        "interface": {"type": "DynamicModelChoiceField", "required": True},
        "master_only": {"type": "TypedChoiceField", "required": True},
        "local_priority": {"type": "IntegerField", "required": False},
        "ip_address": {"type": "DynamicModelChoiceField", "required": False},
        "multicast_address": {"type": "TypedChoiceField", "required": False},
        "log_announce_interval": {"type": "IntegerField", "required": False},
        "log_sync_interval": {"type": "IntegerField", "required": False},
        "log_min_delay_req_interval": {"type": "IntegerField", "required": False},
        "log_min_pdelay_req_interval": {"type": "IntegerField", "required": False},
        "delay_asymmetry_ns": {"type": "IntegerField", "required": False},
        "synce_enabled": {"type": "BooleanField", "required": False},
        "synce_ql_out": {"type": "TypedChoiceField", "required": False},
        "synce_ql_in_expected": {"type": "TypedChoiceField", "required": False},
    },
    "TimingPortImportForm": {
        "master_only": {"type": "CSVBooleanField", "required": True},
        "local_priority": {"type": "IntegerField", "required": False},
        "ip_address": {"type": "CSVAddressField", "required": False},
        "multicast_address": {"type": "CSVChoiceField", "required": False},
        "log_announce_interval": {"type": "IntegerField", "required": False},
        "log_sync_interval": {"type": "IntegerField", "required": False},
        "log_min_delay_req_interval": {"type": "IntegerField", "required": False},
        "log_min_pdelay_req_interval": {"type": "IntegerField", "required": False},
        "delay_asymmetry_ns": {"type": "IntegerField", "required": False},
        "synce_enabled": {"type": "CSVBooleanField", "required": False},
        "synce_ql_out": {"type": "CSVChoiceField", "required": False},
        "synce_ql_in_expected": {"type": "CSVChoiceField", "required": False},
        "domain": {"type": "CSVModelChoiceField", "required": True},
        "device": {"type": "CSVNameField", "required": True},
        "interface": {"type": "CSVNameField", "required": True},
    },
    "TimingSourceBulkEditForm": {
        "rank": {"type": "IntegerField", "required": False},
        "link_time_error_ns": {"type": "IntegerField", "required": False},
    },
    "TimingSourceFilterForm": {
        "domain_id": {"type": "DynamicModelMultipleChoiceField", "required": False},
        "device_id": {"type": "DynamicModelMultipleChoiceField", "required": False},
        "clock_id": {"type": "DynamicModelMultipleChoiceField", "required": False},
        "port_id": {"type": "DynamicModelMultipleChoiceField", "required": False},
        "upstream_id": {"type": "DynamicModelMultipleChoiceField", "required": False},
        "tag": {"type": "TagFilterField", "required": False},
    },
    "TimingSourceForm": {
        "clock": {"type": "DynamicModelChoiceField", "required": True},
        "rank": {"type": "IntegerField", "required": True},
        "port": {"type": "DynamicModelChoiceField", "required": True},
        "upstream": {"type": "DynamicModelChoiceField", "required": True},
        "link_time_error_ns": {"type": "IntegerField", "required": False},
    },
    "TimingSourceImportForm": {
        "rank": {"type": "IntegerField", "required": True},
        "link_time_error_ns": {"type": "IntegerField", "required": False},
        "domain": {"type": "CSVModelChoiceField", "required": True},
        "device": {"type": "CSVNameField", "required": True},
        "interface": {"type": "CSVNameField", "required": True},
        "upstream_device": {"type": "CSVNameField", "required": True},
        "upstream_interface": {"type": "CSVNameField", "required": True},
    },
}
SERIALIZER_FIELDS = {
    "ClockNodeSerializer": {
        "id": {"read_only": True, "required": False},
        "url": {"read_only": True, "required": False},
        "display_url": {"read_only": True, "required": False},
        "display": {"read_only": True, "required": False},
        "device": {"read_only": False, "required": True},
        "domain": {"read_only": False, "required": True},
        "status": {"read_only": False, "required": False},
        "role": {"read_only": False, "required": True},
        "slave_only": {"read_only": False, "required": False},
        "primary_reference": {"read_only": False, "required": False},
        "clock_class": {"read_only": False, "required": False},
        "clock_accuracy": {"read_only": False, "required": False},
        "offset_scaled_log_variance": {"read_only": False, "required": False},
        "priority1": {"read_only": False, "required": False},
        "priority2": {"read_only": False, "required": False},
        "local_priority": {"read_only": False, "required": False},
        "performance_class": {"read_only": False, "required": False},
        "holdover_spec": {"read_only": False, "required": False},
        "description": {"read_only": False, "required": False},
        "comments": {"read_only": False, "required": False},
        "owner": {"read_only": False, "required": False},
        "tags": {"read_only": False, "required": False},
        "custom_fields": {"read_only": False, "required": False},
        "created": {"read_only": True, "required": False},
        "last_updated": {"read_only": True, "required": False},
    },
    "TimingDomainSerializer": {
        "id": {"read_only": True, "required": False},
        "url": {"read_only": True, "required": False},
        "display_url": {"read_only": True, "required": False},
        "display": {"read_only": True, "required": False},
        "name": {"read_only": False, "required": True},
        "tenant": {"read_only": False, "required": False},
        "profile": {"read_only": False, "required": True},
        "domain_number": {"read_only": False, "required": True},
        "transport": {"read_only": False, "required": True},
        "delay_mechanism": {"read_only": False, "required": True},
        "network_limit_ns": {"read_only": False, "required": False},
        "dynamic_allowance_ns": {"read_only": False, "required": False},
        "synce_option": {"read_only": False, "required": False},
        "description": {"read_only": False, "required": False},
        "comments": {"read_only": False, "required": False},
        "owner": {"read_only": False, "required": False},
        "tags": {"read_only": False, "required": False},
        "custom_fields": {"read_only": False, "required": False},
        "created": {"read_only": True, "required": False},
        "last_updated": {"read_only": True, "required": False},
    },
    "TimingPortSerializer": {
        "id": {"read_only": True, "required": False},
        "url": {"read_only": True, "required": False},
        "display_url": {"read_only": True, "required": False},
        "display": {"read_only": True, "required": False},
        "clock": {"read_only": False, "required": True},
        "interface": {"read_only": False, "required": True},
        "master_only": {"read_only": False, "required": True},
        "local_priority": {"read_only": False, "required": False},
        "ip_address": {"read_only": False, "required": False},
        "multicast_address": {"read_only": False, "required": False},
        "log_announce_interval": {"read_only": False, "required": False},
        "log_sync_interval": {"read_only": False, "required": False},
        "log_min_delay_req_interval": {"read_only": False, "required": False},
        "log_min_pdelay_req_interval": {"read_only": False, "required": False},
        "delay_asymmetry_ns": {"read_only": False, "required": False},
        "synce_enabled": {"read_only": False, "required": False},
        "synce_ql_out": {"read_only": False, "required": False},
        "synce_ql_in_expected": {"read_only": False, "required": False},
        "tags": {"read_only": False, "required": False},
        "custom_fields": {"read_only": False, "required": False},
        "created": {"read_only": True, "required": False},
        "last_updated": {"read_only": True, "required": False},
    },
    "TimingSourceSerializer": {
        "id": {"read_only": True, "required": False},
        "url": {"read_only": True, "required": False},
        "display_url": {"read_only": True, "required": False},
        "display": {"read_only": True, "required": False},
        "clock": {"read_only": False, "required": True},
        "rank": {"read_only": False, "required": True},
        "port": {"read_only": False, "required": True},
        "upstream": {"read_only": False, "required": True},
        "link_time_error_ns": {"read_only": False, "required": False},
        "tags": {"read_only": False, "required": False},
        "custom_fields": {"read_only": False, "required": False},
        "created": {"read_only": True, "required": False},
        "last_updated": {"read_only": True, "required": False},
    },
}
TABLE_COLUMNS = {
    "ClockNodeTable": {
        "columns": [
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
            "tags",
            "created",
            "last_updated",
        ],
        "default_columns": ["pk", "id", "device", "domain", "status", "role", "primary_reference", "performance_class"],
    },
    "TimingDomainTable": {
        "columns": [
            "name",
            "profile",
            "domain_number",
            "transport",
            "delay_mechanism",
            "network_limit_ns",
            "dynamic_allowance_ns",
            "synce_option",
            "description",
            "tags",
            "created",
            "last_updated",
        ],
        "default_columns": ["pk", "name", "profile", "domain_number", "transport", "tenant"],
    },
    "TimingPortTable": {
        "columns": [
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
            "created",
            "last_updated",
        ],
        "default_columns": ["pk", "id", "clock", "interface", "master_only", "synce_enabled"],
    },
    "TimingSourceTable": {
        "columns": ["clock", "rank", "port", "upstream", "link_time_error_ns", "tags", "created", "last_updated"],
        "default_columns": ["pk", "id", "clock", "rank", "port", "upstream", "link_time_error_ns"],
    },
}
FILTERS = {
    "ClockNodeFilterSet": [
        "clock_accuracy",
        "clock_class",
        "comments",
        "description",
        "device",
        "device_id",
        "domain",
        "domain_id",
        "holdover_spec",
        "id",
        "local_priority",
        "offset_scaled_log_variance",
        "performance_class",
        "primary_reference",
        "priority1",
        "priority2",
        "role",
        "slave_only",
        "status",
    ],
    "TimingDomainFilterSet": [
        "comments",
        "delay_mechanism",
        "description",
        "domain_number",
        "dynamic_allowance_ns",
        "id",
        "name",
        "network_limit_ns",
        "profile",
        "synce_option",
        "transport",
    ],
    "TimingPortFilterSet": [
        "clock_id",
        "delay_asymmetry_ns",
        "device",
        "device_id",
        "domain",
        "domain_id",
        "id",
        "interface",
        "interface_id",
        "ip_address_id",
        "local_priority",
        "log_announce_interval",
        "log_min_delay_req_interval",
        "log_min_pdelay_req_interval",
        "log_sync_interval",
        "master_only",
        "multicast_address",
        "synce_enabled",
        "synce_ql_in_expected",
        "synce_ql_out",
    ],
    "TimingSourceFilterSet": [
        "clock_id",
        "device",
        "device_id",
        "domain",
        "domain_id",
        "id",
        "link_time_error_ns",
        "port_id",
        "rank",
        "upstream_id",
    ],
}


def _netbox_bases(cls: type) -> list[type]:
    """Return the base classes that do not belong to this plugin."""
    return [base for base in cls.__mro__[1:] if not base.__module__.startswith("netbox_timing")]


def _inherited(cls: type, attribute: str) -> set[str]:
    """Return the names that NetBox's own base classes bring; a release of NetBox may add to them."""
    return {name for base in _netbox_bases(cls) for name in getattr(base, attribute, None) or ()}


def _model_facts(model: type[Model]) -> dict[str, dict[str, Any]]:
    """Return the pinned facts of a model's fields as the running code states them."""
    facts: dict[str, dict[str, Any]] = {}
    inherited = {f.name for base in _netbox_bases(model) if hasattr(base, "_meta") for f in base._meta.get_fields()}  # noqa: SLF001 - as below
    for f in model._meta.get_fields():  # noqa: SLF001 - Django's documented model metadata API
        if not (getattr(f, "concrete", False) or f.is_relation):
            continue
        if f.name in inherited:
            continue
        if f.name not in MODEL_FIELDS.get(model.__name__, {}):
            if type(f).__name__ not in UNPINNED_FIELD_TYPES:
                facts[f.name] = {"type": type(f).__name__, "pinned": False}  # a field the contract does not know
            continue
        d: dict[str, Any] = {"type": type(f).__name__}
        pinned = MODEL_FIELDS[model.__name__][f.name]
        if "blank" in pinned:
            d["blank"] = bool(getattr(f, "blank", False))
        if "null" in pinned:
            d["null"] = bool(getattr(f, "null", False))
        if "max_length" in pinned:
            d["max_length"] = getattr(f, "max_length", None)
        if "default" in pinned:
            dflt = getattr(f, "default", None)
            d["default"] = dflt if isinstance(dflt, (str, int, float, bool)) else str(dflt)
        if "related" in pinned:
            rm = f.related_model._meta  # noqa: SLF001 - Django's documented model metadata API
            d["related"] = f"{rm.app_label}.{rm.model_name}"
        if "on_delete" in pinned:
            d["on_delete"] = getattr(f.remote_field.on_delete, "__name__", str(f.remote_field.on_delete))
        if "choices" in pinned:
            d["choices"] = [str(c[0]) for c in (f.choices or [])][:40]
        facts[f.name] = d
    return facts


class DeclaredContractTest(TestCase):
    """Every pinned literal matches the running code."""

    def test_model_fields(self) -> None:
        """Every field that a model adds has the pinned type, optionality, length, default, relation and choices."""
        for name, expected in MODEL_FIELDS.items():
            with self.subTest(model=name):
                model = apps.get_model("netbox_timing", name)
                self.assertEqual(_model_facts(model), expected)

    def test_form_fields(self) -> None:
        """Every form adds exactly the pinned fields, each of the pinned type and required or not."""
        for name, expected in FORM_FIELDS.items():
            with self.subTest(form=name):
                cls = getattr(forms, name)
                inherited = _inherited(cls, "base_fields")
                live = {
                    n: {"type": type(f).__name__, "required": bool(f.required)}
                    for n, f in cls.base_fields.items()
                    if n not in inherited
                }
                self.assertEqual(live, expected)

    def test_serializer_fields(self) -> None:
        """Every serializer carries exactly the pinned fields, each read-only and required or not as pinned."""
        for name, expected in SERIALIZER_FIELDS.items():
            with self.subTest(serializer=name):
                inst = getattr(serializers, name)()
                live = {
                    n: {"read_only": bool(f.read_only), "required": bool(f.required)} for n, f in inst.fields.items()
                }
                self.assertEqual(live, expected)

    def test_table_columns(self) -> None:
        """Every table adds exactly the pinned columns and shows the pinned ones by default."""
        for name, expected in TABLE_COLUMNS.items():
            with self.subTest(table=name):
                cls = getattr(tables, name)
                live = {
                    "columns": [n for n in cls.base_columns if n not in _inherited(cls, "base_columns")],
                    "default_columns": list(getattr(cls.Meta, "default_columns", []) or []),
                }
                self.assertEqual(live, expected)

    def test_filters(self) -> None:
        """Every filter set adds exactly the pinned filters; NetBox derives the lookups of each by itself."""
        for name, expected in FILTERS.items():
            with self.subTest(filterset=name):
                cls = getattr(filtersets, name)
                inherited = _inherited(cls, "base_filters")
                live = sorted(n for n in cls.base_filters if "__" not in n and n not in inherited)
                self.assertEqual(live, expected)
