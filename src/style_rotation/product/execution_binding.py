"""One explicitly migrated execution input contract; never rewrite inputs on read."""

import copy
import json
from contextlib import nullcontext

from sqlalchemy import text

from style_rotation.core.canonical import sha256_hexdigest


def migrate_configuration(configuration):
    """Used only at migration/promotion publication, not by experiment execution."""
    from style_rotation.data.production import PRODUCTION_LANES

    channels = {v.activation_channel: v.research_source_channel for v in PRODUCTION_LANES.values()}

    def visit(value):
        if isinstance(value, dict):
            return {
                key: channels.get(item, item)
                if key == "activation_channel" and isinstance(item, str)
                else visit(item)
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [visit(item) for item in value]
        return value

    result = copy.deepcopy(configuration)
    if "framework_selection" not in result:
        raise ValueError("execution_binding_requires_framework_product")
    result["framework_selection"] = visit(result["framework_selection"])
    return result


def publish_execution_binding(engine, version, configuration, release_sha, *, connection=None):
    migrated = migrate_configuration(configuration)
    source_sha = sha256_hexdigest(configuration)
    fingerprint = sha256_hexdigest(
        dict(version=version, release=release_sha, source=source_sha, configuration=migrated)
    )
    with nullcontext(connection) if connection is not None else engine.begin() as c:
        c.execute(
            text("""INSERT INTO product.execution_binding
            (product_version_id,contract_release_sha256,source_configuration_sha256,
             configuration_document,binding_fingerprint)
            VALUES(:v,:r,:s,CAST(:d AS jsonb),:f) ON CONFLICT DO NOTHING"""),
            dict(v=version, r=release_sha, s=source_sha, d=json.dumps(migrated), f=fingerprint),
        )
        observed = c.scalar(
            text("""SELECT binding_fingerprint FROM product.execution_binding
            WHERE product_version_id=:v AND contract_release_sha256=:r"""),
            dict(v=version, r=release_sha),
        )
        if observed != fingerprint:
            raise ValueError("execution_binding_existing_content_differs")
    return fingerprint


def execution_configuration(engine, version, configuration):
    from style_rotation.config.current_release import current_release_manifest

    current = current_release_manifest()
    if current.system_version != "0.30.0" or "framework_selection" not in configuration:
        return configuration
    release_sha = current.contract_release.manifest_sha256
    with engine.connect() as c:
        row = (
            c.execute(
                text("""SELECT * FROM product.execution_binding
            WHERE product_version_id=:v AND contract_release_sha256=:r"""),
                dict(v=version, r=release_sha),
            )
            .mappings()
            .one_or_none()
        )
    if row is None:
        raise ValueError("product_execution_input_migration_missing")
    source_sha = sha256_hexdigest(configuration)
    if source_sha != row["source_configuration_sha256"]:
        raise ValueError("product_execution_source_configuration_changed")
    expected = sha256_hexdigest(
        dict(
            version=version,
            release=release_sha,
            source=source_sha,
            configuration=row["configuration_document"],
        )
    )
    if expected != row["binding_fingerprint"]:
        raise ValueError("product_execution_binding_corrupt")
    result = copy.deepcopy(row["configuration_document"])
    result["execution_binding_fingerprint"] = expected
    return result
