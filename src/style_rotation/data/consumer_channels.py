"""Validate explicitly published consumer inputs; never rewrite channels at runtime."""
import copy
from style_rotation.data.production import PRODUCTION_LANES


def canonical_selection(document):
    old_channels = {v.activation_channel for v in PRODUCTION_LANES.values()}
    def validate(value):
        if isinstance(value,dict):
            if value.get("activation_channel") in old_channels:
                raise ValueError("consumer_input_must_be_explicitly_migrated")
            for item in value.values():
                validate(item)
        elif isinstance(value,list):
            for item in value:
                validate(item)
    validate(document)
    return copy.deepcopy(document)
