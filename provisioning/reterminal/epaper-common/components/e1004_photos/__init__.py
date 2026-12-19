# e1004_photos — ESPHome external component: the E1004 photo frame's device side.
# Mounts the microSD (SD over the SPI bus SHARED with the ePaper, via the repo's ha_sdcard IDF component),
# accepts pre-converted 4-bit BMPs over HTTP (token-gated), lists/deletes them, and draws one onto the display.
# Design: docs/design/e1004-photo-frame.md. All card access runs in the MAIN LOOP while `busy` is false
# (the display drives its own chip-selects mid-transfer, so the card must never be touched then).
from pathlib import Path

import esphome.codegen as cg
import esphome.config_validation as cv
from esphome.components import esp32, web_server_base
from esphome.components.web_server_base import CONF_WEB_SERVER_BASE_ID
from esphome.const import CONF_ID

DEPENDENCIES = ["esp32", "spi"]
AUTO_LOAD = ["web_server_base"]

ns = cg.esphome_ns.namespace("e1004_photos")
E1004Photos = ns.class_("E1004Photos", cg.Component)

CONF_TOKEN = "token"
CONF_CS_PIN = "cs_pin"
CONF_POWER_PIN = "power_pin"
CONF_DETECT_PIN = "detect_pin"
CONF_SPI_HOST = "spi_host"
CONF_DIRECTORY = "directory"
CONF_BUSY = "busy"

# repo-root/firmware/components/ha_sdcard, found relative to this file (works natively and in the tools/esphome
# container, which mounts <repo>/firmware at /firmware next to <repo>/provisioning at /prov).
HA_SDCARD = Path(__file__).resolve().parents[5] / "firmware" / "components" / "ha_sdcard"

CONFIG_SCHEMA = cv.Schema(
    {
        cv.GenerateID(): cv.declare_id(E1004Photos),
        cv.GenerateID(CONF_WEB_SERVER_BASE_ID): cv.use_id(web_server_base.WebServerBase),
        cv.Required(CONF_TOKEN): cv.All(cv.string_strict, cv.Length(min=24)),
        cv.Optional(CONF_CS_PIN, default=14): cv.int_range(0, 48),
        cv.Optional(CONF_POWER_PIN, default=16): cv.int_range(-1, 48),   # active-high load switch (TPS22916)
        cv.Optional(CONF_DETECT_PIN, default=15): cv.int_range(-1, 48),  # card-detect, pulled up (1M)
        cv.Optional(CONF_SPI_HOST, default=1): cv.int_range(1, 2),       # SPI2_HOST = 1
        cv.Optional(CONF_DIRECTORY, default="/sdcard/photos"): cv.string_strict,
        cv.Required(CONF_BUSY): cv.returning_lambda,
    }
).extend(cv.COMPONENT_SCHEMA)


async def to_code(config):
    if not (HA_SDCARD / "ha_sdcard.c").exists():
        raise cv.Invalid(f"ha_sdcard component not found at {HA_SDCARD} (tools/esphome must mount <repo>/firmware)")
    esp32.add_idf_component(name="ha_sdcard", path=str(HA_SDCARD))
    esp32.require_fatfs()
    esp32.require_vfs_dir()          # ESPHome disables VFS dir ops by default: opendir/mkdir/rename/unlink -> ENOSYS
    for comp in ("sdmmc", "esp_driver_sdmmc", "esp_driver_sdspi"):
        esp32.include_builtin_idf_component(comp)
    # FAT long file names: the IDF default is 8.3 only, and photo names are up to 40 chars (+ ".bmp"/".tmp").
    esp32.add_idf_sdkconfig_option("CONFIG_FATFS_LFN_HEAP", True)
    esp32.add_idf_sdkconfig_option("CONFIG_FATFS_MAX_LFN", 255)

    base = await cg.get_variable(config[CONF_WEB_SERVER_BASE_ID])
    var = cg.new_Pvariable(config[CONF_ID], base)
    await cg.register_component(var, config)
    cg.add(var.set_token(config[CONF_TOKEN]))
    cg.add(var.set_pins(config[CONF_CS_PIN], config[CONF_POWER_PIN], config[CONF_DETECT_PIN], config[CONF_SPI_HOST]))
    cg.add(var.set_directory(config[CONF_DIRECTORY]))
    busy = await cg.process_lambda(config[CONF_BUSY], [], return_type=cg.bool_)
    cg.add(var.set_busy(busy))
