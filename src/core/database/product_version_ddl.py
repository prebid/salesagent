"""PostgreSQL publication and purchase constraints shared by schema creation and migrations."""

from collections.abc import Callable
from typing import Any

from sqlalchemy import Connection, MetaData, text

DIRECT = ("products", "pricing_options", "product_connections", "product_publisher_selections")
PROFILE = ("inventory_profiles", "inventory_profile_publisher_selections")


def install_after_create(metadata: MetaData, connection: Connection, **kwargs: Any) -> None:
    if any(table.name == "product_versions" for table in kwargs.get("tables", ())):
        install(lambda statement: connection.execute(text(statement)))
        if any(table.name == "media_packages" for table in kwargs.get("tables", ())):
            install_bookings(lambda statement: connection.execute(text(statement)))


def install(execute: Callable[[str], object]) -> None:
    execute("""
        CREATE OR REPLACE FUNCTION publish_product_version(t text, pid text) RETURNS void
        LANGUAGE plpgsql AS $$
        DECLARE offer jsonb; current_id bigint; new_id bigint;
        BEGIN
            SELECT published_version_id INTO current_id FROM products
            WHERE tenant_id=t AND product_id=pid FOR UPDATE;
            IF NOT FOUND THEN RETURN; END IF;
            SELECT jsonb_build_object(
                'product', to_jsonb(p) - 'published_version_id' - 'implementation_config',
                'profile', (SELECT jsonb_build_object('format_ids', ip.format_ids, 'format_options', ip.format_options)
                            FROM inventory_profiles ip WHERE ip.id=p.inventory_profile_id),
                'pricing_options', COALESCE((SELECT jsonb_agg(to_jsonb(o) - 'id' ORDER BY o.pricing_option_id)
                    FROM pricing_options o WHERE (o.tenant_id,o.product_id)=(t,pid)), '[]'),
                'connections', COALESCE((SELECT jsonb_object_agg(c.connection_id,
                    jsonb_build_object('adapter_key', a.adapter_type, 'document', c.config_document, 'review', c.requires_review))
                    FROM product_connections c JOIN ad_server_connections a USING (tenant_id, connection_id) WHERE (c.tenant_id,c.product_id)=(t,pid)), '{}'),
                'publisher_properties', COALESCE((SELECT jsonb_agg(jsonb_strip_nulls(s.doc) ORDER BY s.doc)
                    FROM (
                        SELECT to_jsonb(ps)-'id'-'tenant_id'-'product_id' AS doc FROM product_publisher_selections ps
                        WHERE p.inventory_profile_id IS NULL AND (ps.tenant_id,ps.product_id)=(t,pid)
                        UNION ALL
                        SELECT to_jsonb(ps)-'id'-'tenant_id'-'inventory_profile_id'
                        FROM inventory_profile_publisher_selections ps
                        WHERE ps.tenant_id=t AND ps.inventory_profile_id=p.inventory_profile_id
                    ) s), '[]'),
                'publisher_formats', COALESCE((SELECT jsonb_agg(to_jsonb(f)-'tenant_id'
                        ORDER BY f.publisher_domain,f.format_option_id)
                    FROM publisher_format_options f
                    WHERE f.tenant_id=t AND EXISTS (
                        SELECT FROM jsonb_array_elements(COALESCE(p.format_options,'[]') || COALESCE(
                            (SELECT ip.format_options FROM inventory_profiles ip WHERE ip.id=p.inventory_profile_id),'[]')) AS d
                        WHERE (d->>'publisher_domain',d->>'format_option_id')=(f.publisher_domain,f.format_option_id)
                    )), '[]')
            ) INTO offer FROM products p WHERE (p.tenant_id,p.product_id)=(t,pid);
            IF EXISTS (SELECT FROM product_versions WHERE version_id=current_id AND terms=offer) THEN RETURN; END IF;
            INSERT INTO product_versions(tenant_id,product_id,terms) VALUES(t,pid,offer) RETURNING version_id INTO new_id;
            UPDATE products SET published_version_id=new_id WHERE (tenant_id,product_id)=(t,pid);
        END $$
    """)
    execute("""
        CREATE OR REPLACE FUNCTION publish_changed_product() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP IN ('UPDATE','DELETE') THEN PERFORM publish_product_version(OLD.tenant_id,OLD.product_id); END IF;
            IF TG_OP='INSERT' OR (TG_OP='UPDATE' AND (OLD.tenant_id,OLD.product_id)<>(NEW.tenant_id,NEW.product_id))
            THEN PERFORM publish_product_version(NEW.tenant_id,NEW.product_id); END IF;
            RETURN NULL;
        END $$
    """)
    for table in DIRECT:
        execute(
            f"CREATE CONSTRAINT TRIGGER publish_offer AFTER INSERT OR UPDATE OR DELETE ON {table} "
            "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION publish_changed_product()"
        )
    execute("""
        CREATE OR REPLACE FUNCTION publish_linked_offers() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE changed jsonb; old_data jsonb; item record;
        BEGIN
            IF TG_OP<>'DELETE' THEN changed=to_jsonb(NEW); END IF;
            IF TG_OP<>'INSERT' THEN old_data=to_jsonb(OLD); END IF;
            FOR item IN SELECT p.tenant_id,p.product_id FROM products p
                LEFT JOIN inventory_profiles ip ON ip.id=p.inventory_profile_id
                WHERE (TG_TABLE_NAME='publisher_format_options' AND EXISTS (
                    SELECT FROM jsonb_array_elements(COALESCE(p.format_options,'[]') || COALESCE(ip.format_options,'[]')) d
                    WHERE (p.tenant_id,d->>'publisher_domain',d->>'format_option_id') IN (
                        (changed->>'tenant_id',changed->>'publisher_domain',changed->>'format_option_id'),
                        (old_data->>'tenant_id',old_data->>'publisher_domain',old_data->>'format_option_id')
                    )
                )) OR (TG_TABLE_NAME<>'publisher_format_options' AND p.inventory_profile_id IN (
                    COALESCE(changed->>'inventory_profile_id',changed->>'id')::int,
                    COALESCE(old_data->>'inventory_profile_id',old_data->>'id')::int))
                ORDER BY p.tenant_id,p.product_id
            LOOP PERFORM publish_product_version(item.tenant_id,item.product_id); END LOOP;
            RETURN NULL;
        END $$
    """)
    for table in (*PROFILE, "publisher_format_options"):
        execute(
            f"CREATE CONSTRAINT TRIGGER publish_offers AFTER INSERT OR UPDATE OR DELETE ON {table} "
            "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION publish_linked_offers()"
        )
    execute("""
        CREATE OR REPLACE FUNCTION refuse_version_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'published product versions are immutable'; END $$
    """)
    execute(
        "CREATE OR REPLACE TRIGGER immutable_offer BEFORE UPDATE ON product_versions "
        "FOR EACH ROW EXECUTE FUNCTION refuse_version_mutation()"
    )


def install_bookings(execute: Callable[[str], object]) -> None:
    """Keep package identity and tenant immutable after a purchase is recorded."""
    execute("""
        CREATE OR REPLACE FUNCTION preserve_buy_tenant() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.tenant_id IS DISTINCT FROM OLD.tenant_id AND EXISTS (
                SELECT FROM media_packages WHERE media_buy_id=OLD.media_buy_id
            ) THEN
                RAISE EXCEPTION 'a media buy cannot transfer its purchases to another tenant';
            END IF;
            RETURN NEW;
        END $$
    """)
    execute(
        "CREATE OR REPLACE TRIGGER preserve_buy_tenant BEFORE UPDATE OF tenant_id ON media_buys "
        "FOR EACH ROW EXECUTE FUNCTION preserve_buy_tenant()"
    )
    execute("""
        CREATE OR REPLACE FUNCTION check_package_version() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP='UPDATE' AND NEW.booked_version_id<>OLD.booked_version_id THEN
                RAISE EXCEPTION 'an accepted package cannot change product version';
            END IF;
            IF NOT EXISTS (SELECT FROM product_versions v JOIN media_buys b USING (tenant_id)
                WHERE b.media_buy_id=NEW.media_buy_id AND v.version_id=NEW.booked_version_id
                  AND v.product_id=NEW.package_config->>'product_id' FOR SHARE OF b)
            THEN RAISE EXCEPTION 'booked product version does not belong to the purchase'; END IF;
            RETURN NEW;
        END $$
    """)
    execute(
        "CREATE OR REPLACE TRIGGER validate_booked_offer BEFORE INSERT OR UPDATE OF booked_version_id,media_buy_id,package_config "
        "ON media_packages FOR EACH ROW EXECUTE FUNCTION check_package_version()"
    )
