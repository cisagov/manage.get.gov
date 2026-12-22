from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("registrar", "0201_rename_generic_org_type_domaininformation_organization_type_and_more"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name="seniorofficial",
            constraint=models.UniqueConstraint(
                condition=models.Q(("state_tribe__isnull", False)),
                fields=("state_tribe",),
                name="senior_official_unique_state_tribe",
            ),
        ),
        migrations.AddConstraint(
            model_name="seniorofficial",
            constraint=models.UniqueConstraint(
                condition=models.Q(("federal_tribe__isnull", False)),
                fields=("federal_tribe",),
                name="senior_official_unique_federal_tribe",
            ),
        ),
    ]
