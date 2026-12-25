from django.db import migrations, models


def recalculate(apps, schema_editor):
    from tracks.elevation import elevation_totals
    from tracks.services import line_segments

    tracks = apps.get_model("tracks", "Track").objects.using(schema_editor.connection.alias)
    for pk, feature in tracks.values_list("pk", "geojson").iterator(chunk_size=32):
        gain, loss = elevation_totals(line_segments(feature.get("geometry")))
        tracks.filter(pk=pk).update(
            gpxpy_gain_m=models.F("elevation_gain_m"),
            gpxpy_loss_m=models.F("elevation_loss_m"),
            elevation_gain_m=gain,
            elevation_loss_m=loss,
        )


def restore(apps, schema_editor):
    apps.get_model("tracks", "Track").objects.using(schema_editor.connection.alias).update(
        elevation_gain_m=models.F("gpxpy_gain_m"),
        elevation_loss_m=models.F("gpxpy_loss_m"),
    )


class Migration(migrations.Migration):
    dependencies = [("tracks", "0008_tracktimeline")]
    operations = [
        migrations.AddField(
            model_name="track",
            name="gpxpy_gain_m",
            field=models.FloatField("набор по gpxpy, м", default=0, editable=False),
        ),
        migrations.AddField(
            model_name="track",
            name="gpxpy_loss_m",
            field=models.FloatField("сброс по gpxpy, м", default=0, editable=False),
        ),
        migrations.RunPython(recalculate, restore),
    ]
