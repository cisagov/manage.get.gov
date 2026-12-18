from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("registrar", "0202_senior_official_one_per_tribe"),
    ]

    operations = [
        migrations.RunSQL(
            sql=[
                # Copy tribal leader data when a tribe is linked, otherwise leave the SeniorOfficial fields unchanged.
                """
                CREATE FUNCTION registrar_sync_senior_official_from_tribe()
                RETURNS trigger
                LANGUAGE plpgsql
                AS $$
                DECLARE
                    leader_first_name text;
                    leader_last_name text;
                    leader_title text;
                    leader_suffix text;
                    leader_email text;
                    leader_phone text;
                    leader_source_updated_at timestamp with time zone;
                BEGIN
                    -- Store missing values as NULL. SeniorOfficial has one email field, so use
                    -- the first array element, even if the array's lower bound is not 1.
                    IF NEW.federal_tribe_id IS NOT NULL THEN
                        SELECT
                            NULLIF(tribe.first_name, ''),
                            NULLIF(tribe.last_name, ''),
                            NULLIF(tribe.job_title, ''),
                            NULLIF(tribe.suffix, ''),
                            NULLIF(tribe.email[array_lower(tribe.email, 1)], ''),
                            NULLIF(tribe.phone, ''),
                            tribe.updated_at
                        INTO
                            leader_first_name,
                            leader_last_name,
                            leader_title,
                            leader_suffix,
                            leader_email,
                            leader_phone,
                            leader_source_updated_at
                        FROM registrar_federaltribe AS tribe
                        WHERE tribe.id = NEW.federal_tribe_id;
                    ELSIF NEW.state_tribe_id IS NOT NULL THEN
                        SELECT
                            NULLIF(tribe.tribal_leader_first_name, ''),
                            NULLIF(tribe.tribal_leader_last_name, ''),
                            NULL::text, -- StateTribe has no title field.
                            NULLIF(tribe.suffix, ''),
                            NULLIF(tribe.email[array_lower(tribe.email, 1)], ''),
                            NULLIF(tribe.phone, ''),
                            tribe.updated_at
                        INTO
                            leader_first_name,
                            leader_last_name,
                            leader_title,
                            leader_suffix,
                            leader_email,
                            leader_phone,
                            leader_source_updated_at
                        FROM registrar_statetribe AS tribe
                        WHERE tribe.id = NEW.state_tribe_id;
                    ELSE
                        RETURN NEW;
                    END IF;

                    NEW.first_name := leader_first_name;
                    NEW.last_name := leader_last_name;
                    NEW.title := leader_title;
                    NEW.suffix := leader_suffix;
                    NEW.email := leader_email;
                    NEW.phone := leader_phone;
                    NEW.tribal_leader_updated_at := GREATEST(leader_source_updated_at, statement_timestamp());
                    NEW.updated_at := GREATEST(NEW.updated_at, statement_timestamp());
                    RETURN NEW;
                END;
                $$;
                """,
                # Before each SeniorOfficial insert or update, run the sync function defined above.
                """
                CREATE TRIGGER registrar_seniorofficial_sync_tribal_leader
                BEFORE INSERT OR UPDATE ON registrar_seniorofficial
                FOR EACH ROW
                EXECUTE FUNCTION registrar_sync_senior_official_from_tribe();
                """,
                # Update the sync timestamp on its linked SeniorOfficial. That row update fires the
                # trigger to copy leader fields (if there is a link).
                """
                CREATE FUNCTION registrar_refresh_senior_official_from_federal_tribe()
                RETURNS trigger
                LANGUAGE plpgsql
                AS $$
                BEGIN
                    UPDATE registrar_seniorofficial
                    SET tribal_leader_updated_at = statement_timestamp()
                    WHERE federal_tribe_id = NEW.id;
                    RETURN NEW;
                END;
                $$;
                """,
                # Run the FederalTribe refresh function after each insert or update.
                """
                CREATE TRIGGER registrar_federaltribe_refresh_senior_official
                AFTER INSERT OR UPDATE ON registrar_federaltribe
                FOR EACH ROW
                EXECUTE FUNCTION registrar_refresh_senior_official_from_federal_tribe();
                """,
                # Update the sync timestamp on its linked SeniorOfficial. That row update fires the
                # trigger to copy leader fields (if there is a link).
                """
                CREATE FUNCTION registrar_refresh_senior_official_from_state_tribe()
                RETURNS trigger
                LANGUAGE plpgsql
                AS $$
                BEGIN
                    UPDATE registrar_seniorofficial
                    SET tribal_leader_updated_at = statement_timestamp()
                    WHERE state_tribe_id = NEW.id;
                    RETURN NEW;
                END;
                $$;
                """,
                # Run the StateTribe refresh function after each insert or update.
                """
                CREATE TRIGGER registrar_statetribe_refresh_senior_official
                AFTER INSERT OR UPDATE ON registrar_statetribe
                FOR EACH ROW
                EXECUTE FUNCTION registrar_refresh_senior_official_from_state_tribe();
                """,
                # Applying the migration will run this update so that the SeniorOfficial trigger
                # fires during migration for each existing linked row.  This will repair values
                # copied before these triggers were installed.
                """
                UPDATE registrar_seniorofficial
                SET tribal_leader_updated_at = statement_timestamp()
                WHERE federal_tribe_id IS NOT NULL OR state_tribe_id IS NOT NULL;
                """,
            ],
            reverse_sql=[
                "DROP TRIGGER registrar_statetribe_refresh_senior_official ON registrar_statetribe;",
                "DROP FUNCTION registrar_refresh_senior_official_from_state_tribe();",
                "DROP TRIGGER registrar_federaltribe_refresh_senior_official ON registrar_federaltribe;",
                "DROP FUNCTION registrar_refresh_senior_official_from_federal_tribe();",
                "DROP TRIGGER registrar_seniorofficial_sync_tribal_leader ON registrar_seniorofficial;",
                "DROP FUNCTION registrar_sync_senior_official_from_tribe();",
            ],
        ),
    ]
