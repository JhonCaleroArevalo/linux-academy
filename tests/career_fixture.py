"""An unpublished exercise inserted into the protected introduction."""

from copy import deepcopy


BACKFILL = "test-protected-backfill"


def with_protected_backfill(record):
    manifest = deepcopy(record)
    first_unit = next(unit for unit in manifest["units"] if unit["unit"] == "text-fields")
    index = next(i for i, item in enumerate(first_unit["exercises"]) if item["id"] == "field-inventory")
    item = deepcopy(first_unit["exercises"][index])
    original = item["id"]
    item.update(id=BACKFILL, title="Record a training value", expected="training\n",
                native_input="/var/log/linux-academy-lab/test-protected-backfill/inputs",
                native_inputs=[], native_dependencies=[BACKFILL], native_work="/srv/academy/work/" + BACKFILL,
                fixtures={})
    item["evaluation"].update(position=436, base_seconds=300)
    first_unit["exercises"].insert(index + 1, item)
    manifest["career"]["protected_intro"].append(BACKFILL)
    inventory_index = manifest["exercises"].index(original)
    manifest["exercises"].insert(inventory_index + 1, BACKFILL)
    for field in ("instructions", "topics", "competencies"):
        manifest[field][BACKFILL] = deepcopy(manifest[field][original])
    manifest["version"] = "1:1.2.0~rc3-2"
    return manifest
