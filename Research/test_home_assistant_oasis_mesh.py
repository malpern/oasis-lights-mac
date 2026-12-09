"""Unit tests for RGB color support in the Home Assistant Oasis integration."""

from __future__ import annotations

import asyncio
from enum import StrEnum
import importlib
import importlib.util
from pathlib import Path
import sys
import types
import unittest


REPO_ROOT = Path(__file__).resolve().parent.parent
HA_PACKAGE_DIR = REPO_ROOT / "HomeAssistant" / "oasis_mesh"


def _load_manager_module():
    spec = importlib.util.spec_from_file_location(
        "oasis_mesh.manager", HA_PACKAGE_DIR / "manager.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _install_ha_stubs() -> dict[str, types.ModuleType | None]:
    """Install minimal Home Assistant stubs when running outside an HA venv."""
    previous: dict[str, types.ModuleType | None] = {}

    def register(name: str, module: types.ModuleType) -> None:
        previous[name] = sys.modules.get(name)
        sys.modules[name] = module

    if "voluptuous" not in sys.modules:
        vol = types.ModuleType("voluptuous")
        vol.Optional = lambda key, default=None: key
        register("voluptuous", vol)

    if "homeassistant" not in sys.modules:
        ha = types.ModuleType("homeassistant")
        ha_components = types.ModuleType("homeassistant.components")
        ha_light = types.ModuleType("homeassistant.components.light")

        class ColorMode(StrEnum):
            COLOR_TEMP = "color_temp"
            RGB = "rgb"

        class _Schema:
            def extend(self, _extra):
                return self

        class LightEntity:
            def async_write_ha_state(self) -> None:
                pass

        ha_light.ATTR_BRIGHTNESS = "brightness"
        ha_light.ATTR_COLOR_MODE = "color_mode"
        ha_light.ATTR_COLOR_TEMP_KELVIN = "color_temp_kelvin"
        ha_light.ATTR_RGB_COLOR = "rgb_color"
        ha_light.PLATFORM_SCHEMA = _Schema()
        ha_light.ColorMode = ColorMode
        ha_light.LightEntity = LightEntity

        ha_config_entries = types.ModuleType("homeassistant.config_entries")
        ha_config_entries.ConfigEntry = object

        ha_const = types.ModuleType("homeassistant.const")

        class Platform(StrEnum):
            LIGHT = "light"

        ha_const.Platform = Platform

        ha_core = types.ModuleType("homeassistant.core")
        ha_core.HomeAssistant = object

        ha_helpers = types.ModuleType("homeassistant.helpers")
        ha_cv = types.ModuleType("homeassistant.helpers.config_validation")
        ha_cv.string = str
        ha_cv.port = int
        ha_cv.empty_config_schema = lambda _domain: {}
        ha_helpers.config_validation = ha_cv

        ha_ep = types.ModuleType("homeassistant.helpers.entity_platform")
        ha_ep.AddEntitiesCallback = object

        ha_restore = types.ModuleType("homeassistant.helpers.restore_state")

        class RestoreEntity:
            async def async_added_to_hass(self) -> None:
                pass

            async def async_get_last_state(self):
                return None

        ha_restore.RestoreEntity = RestoreEntity

        ha_typing = types.ModuleType("homeassistant.helpers.typing")
        ha_typing.ConfigType = dict
        ha_typing.DiscoveryInfoType = dict

        for name, mod in (
            ("homeassistant", ha),
            ("homeassistant.components", ha_components),
            ("homeassistant.components.light", ha_light),
            ("homeassistant.config_entries", ha_config_entries),
            ("homeassistant.const", ha_const),
            ("homeassistant.core", ha_core),
            ("homeassistant.helpers", ha_helpers),
            ("homeassistant.helpers.config_validation", ha_cv),
            ("homeassistant.helpers.entity_platform", ha_ep),
            ("homeassistant.helpers.restore_state", ha_restore),
            ("homeassistant.helpers.typing", ha_typing),
        ):
            register(name, mod)

    pkg = types.ModuleType("oasis_mesh")
    pkg.__path__ = [str(HA_PACKAGE_DIR)]
    register("oasis_mesh", pkg)
    register("oasis_mesh.manager", _load_manager_module())

    spec = importlib.util.spec_from_file_location(
        "oasis_mesh.light", HA_PACKAGE_DIR / "light.py"
    )
    assert spec is not None and spec.loader is not None
    light_mod = importlib.util.module_from_spec(spec)
    register("oasis_mesh.light", light_mod)
    spec.loader.exec_module(light_mod)

    return previous


class _FakeState:
    def __init__(self, state: str, attributes: dict) -> None:
        self.state = state
        self.attributes = attributes


class _RecordingManager:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    async def async_send_power(self, destination: int, on: bool) -> None:
        self.calls.append(("power", destination, on))

    async def async_send_brightness(self, destination: int, brightness: int) -> None:
        self.calls.append(("brightness", destination, brightness))

    async def async_send_color_temperature(
        self, destination: int, temperature: int, brightness: int
    ) -> None:
        self.calls.append(("cctb", destination, temperature, brightness))

    async def async_send_rgb_color(
        self, destination: int, red: int, green: int, blue: int
    ) -> None:
        self.calls.append(("color", destination, red, green, blue))

    async def async_bridge_ready(self) -> bool:
        return True


class OasisMeshManagerTests(unittest.IsolatedAsyncioTestCase):
    async def test_send_rgb_color_writes_bridge_color_command(self) -> None:
        manager_mod = _load_manager_module()
        received: list[str] = []

        async def handle(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            line = await reader.readline()
            received.append(line.decode("ascii").strip())
            writer.write(b"OK\n")
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            manager = manager_mod.OasisMeshManager(
                bridge_host="127.0.0.1", bridge_port=port
            )
            await manager.async_send_rgb_color(0x0002, 255, 80, 0)
        finally:
            server.close()
            await server.wait_closed()

        self.assertEqual(received, ["COLOR 2 255 80 0"])

    async def test_send_rgb_color_rejects_invalid_channels(self) -> None:
        manager_mod = _load_manager_module()
        manager = manager_mod.OasisMeshManager(
            bridge_host="127.0.0.1", bridge_port=18765
        )
        for bad in (
            (-1, 0, 0),
            (0, 256, 0),
            (0, 0, True),
            (12.5, 0, 0),
        ):
            with self.assertRaises(ValueError):
                await manager.async_send_rgb_color(0x0002, *bad)  # type: ignore[arg-type]


class OasisMeshLightTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._stub_backup = _install_ha_stubs()
        cls.ha_light = importlib.import_module("homeassistant.components.light")
        cls.light_mod = sys.modules["oasis_mesh.light"]

    @classmethod
    def tearDownClass(cls) -> None:
        for name, old in cls._stub_backup.items():
            if old is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old

    def _make_light(self):
        manager = _RecordingManager()
        light = self.light_mod.OasisMeshLight(
            manager, "Oasis Ambient 1", "oasis_ambient_unicast_0002", 0x0002
        )
        return light, manager

    def test_supported_color_modes_include_rgb_and_color_temp(self) -> None:
        light, _ = self._make_light()
        self.assertEqual(
            light._attr_supported_color_modes,
            {self.ha_light.ColorMode.COLOR_TEMP, self.ha_light.ColorMode.RGB},
        )

    async def test_turn_on_with_rgb_color_from_off_powers_on_then_sets_color(self) -> None:
        light, manager = self._make_light()
        await light.async_turn_on(rgb_color=(37, 99, 235))

        self.assertEqual(
            manager.calls,
            [
                ("power", 0x0002, True),
                ("color", 0x0002, 37, 99, 235),
            ],
        )
        self.assertTrue(light._attr_is_on)
        self.assertEqual(light._attr_color_mode, self.ha_light.ColorMode.RGB)
        self.assertEqual(light._attr_rgb_color, (37, 99, 235))

    async def test_change_rgb_color_while_on_skips_redundant_power(self) -> None:
        light, manager = self._make_light()
        light._attr_is_on = True
        await light.async_turn_on(rgb_color=(16, 185, 129))

        self.assertEqual(manager.calls, [("color", 0x0002, 16, 185, 129)])
        self.assertEqual(light._attr_color_mode, self.ha_light.ColorMode.RGB)
        self.assertEqual(light._attr_rgb_color, (16, 185, 129))

    async def test_turn_on_with_rgb_color_and_brightness_sends_both(self) -> None:
        light, manager = self._make_light()
        light._attr_is_on = True
        await light.async_turn_on(rgb_color=(255, 107, 43), brightness=128)

        self.assertEqual(
            manager.calls,
            [
                ("color", 0x0002, 255, 107, 43),
                ("brightness", 0x0002, 50),
            ],
        )
        self.assertEqual(light._attr_brightness, 128)
        self.assertEqual(light._attr_color_mode, self.ha_light.ColorMode.RGB)
        self.assertEqual(light._attr_rgb_color, (255, 107, 43))

    async def test_turn_on_clamps_out_of_range_rgb_and_rejects_bad_shape(self) -> None:
        light, manager = self._make_light()
        light._attr_is_on = True
        await light.async_turn_on(rgb_color=(-10, 128, 300))

        self.assertEqual(manager.calls, [("color", 0x0002, 0, 128, 255)])
        self.assertEqual(light._attr_rgb_color, (0, 128, 255))

        with self.assertRaises(ValueError):
            await light.async_turn_on(rgb_color=(255, 0))

    async def test_switch_from_rgb_back_to_color_temp_updates_mode(self) -> None:
        light, manager = self._make_light()
        light._attr_is_on = True
        await light.async_turn_on(rgb_color=(255, 0, 0))
        await light.async_turn_on(color_temp_kelvin=3000)

        self.assertEqual(
            manager.calls,
            [
                ("color", 0x0002, 255, 0, 0),
                ("cctb", 0x0002, 3000, 100),
            ],
        )
        self.assertEqual(light._attr_color_mode, self.ha_light.ColorMode.COLOR_TEMP)
        self.assertEqual(light._attr_color_temp_kelvin, 3000)

    async def test_brightness_only_update_preserves_rgb_mode(self) -> None:
        light, manager = self._make_light()
        light._attr_is_on = True
        await light.async_turn_on(rgb_color=(16, 185, 129))
        await light.async_turn_on(brightness=64)

        self.assertEqual(
            manager.calls,
            [
                ("color", 0x0002, 16, 185, 129),
                ("brightness", 0x0002, 25),
            ],
        )
        self.assertEqual(light._attr_color_mode, self.ha_light.ColorMode.RGB)
        self.assertEqual(light._attr_rgb_color, (16, 185, 129))
        self.assertEqual(light._attr_brightness, 64)

    async def test_zero_brightness_with_rgb_turns_light_off(self) -> None:
        light, manager = self._make_light()
        await light.async_turn_on(rgb_color=(255, 0, 0), brightness=0)

        self.assertEqual(manager.calls, [("power", 0x0002, False)])
        self.assertFalse(light._attr_is_on)

    async def test_restore_state_restores_rgb_mode_and_color(self) -> None:
        light, _ = self._make_light()

        async def fake_last_state():
            return _FakeState(
                "on",
                {
                    "brightness": 180,
                    "color_mode": "rgb",
                    "rgb_color": [139, 92, 246],
                },
            )

        light.async_get_last_state = fake_last_state  # type: ignore[method-assign]
        await light.async_added_to_hass()

        self.assertTrue(light._attr_is_on)
        self.assertEqual(light._attr_brightness, 180)
        self.assertEqual(light._attr_color_mode, self.ha_light.ColorMode.RGB)
        self.assertEqual(light._attr_rgb_color, (139, 92, 246))

    async def test_restore_state_ignores_rgb_mode_without_rgb_triplet(self) -> None:
        light, _ = self._make_light()

        async def fake_last_state():
            return _FakeState(
                "on",
                {
                    "brightness": 120,
                    "color_mode": "rgb",
                },
            )

        light.async_get_last_state = fake_last_state  # type: ignore[method-assign]
        await light.async_added_to_hass()

        self.assertEqual(light._attr_color_mode, self.ha_light.ColorMode.COLOR_TEMP)
        self.assertIsNone(light._attr_rgb_color)


if __name__ == "__main__":
    unittest.main()
