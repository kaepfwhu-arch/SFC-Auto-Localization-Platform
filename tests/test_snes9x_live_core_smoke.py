"""Real Stable-Retro/Snes9x VRAM smoke test using a synthetic homebrew ROM.

This test is skipped in the lightweight unit-test environment. The dedicated
GitHub Actions job installs Stable-Retro and runs it against its bundled core.
No commercial ROM or private game data is used.
"""
from __future__ import annotations

import hashlib
import json
import platform
import sys
import tempfile
import unittest
from pathlib import Path

# Direct script execution sets sys.path[0] to tests/, not the repository root.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    import stable_retro
    import numpy as np
except ImportError:  # The main unit-test job intentionally has no emulator dependency.
    stable_retro = None
    np = None

from sfc_platform.snes9x_stable_retro import LibretroVideoRamReader


def build_synthetic_snes_rom(path: Path) -> None:
    rom = bytearray([0xFF]) * 0x8000
    # Initialize native mode, force blank, write one CGRAM color, then display
    # and loop. The program has no game assets or copyrighted content.
    code = bytes.fromhex(
        "78"          # SEI
        "18"          # CLC
        "FB"          # XCE
        "C230"        # REP #$30
        "E220"        # SEP #$20
        "A980"        # LDA #$80
        "8D0021"      # STA $2100
        "A900"        # LDA #$00
        "8D2121"      # STA $2121
        "A91F"        # LDA #$1F
        "8D2221"      # STA $2122
        "A900"        # LDA #$00
        "8D2221"      # STA $2122
        "A980"        # LDA #$80 (increment VRAM address after high-byte writes)
        "8D1521"      # STA $2115
        "A900"        # LDA #$00 (VRAM word address 0)
        "8D1621"      # STA $2116
        "8D1721"      # STA $2117
        "A955"        # LDA #$55 (known VRAM low byte)
        "8D1821"      # STA $2118
        "A9AA"        # LDA #$AA (known VRAM high byte)
        "8D1921"      # STA $2119
        "A90F"        # LDA #$0F
        "8D0021"      # STA $2100
        "80FE"        # BRA -2
    )
    rom[:len(code)] = code
    header = 0x7FC0
    title = b"SFC PLATFORM VRAM TEST"[:21]
    rom[header:header + 21] = title.ljust(21, b" ")
    rom[header + 21] = 0x20
    rom[header + 22] = 0x00
    rom[header + 23] = 0x05
    rom[header + 24] = 0x00
    rom[header + 25] = 0x01
    rom[header + 26] = 0x00
    rom[header + 27] = 0x00
    rom[header + 28:header + 32] = bytes((0xCB, 0xED, 0x34, 0x12))
    rom[0x7FFC:0x7FFE] = bytes((0x00, 0x80))
    if len(rom) != 0x8000:
        raise AssertionError("Synthetic LoROM fixture must be exactly 32 KiB")
    path.write_bytes(rom)


@unittest.skipUnless(stable_retro is not None and np is not None, "Stable-Retro is installed only in the dedicated Snes9x smoke job")
class StableRetroLiveCoreVramSmokeTests(unittest.TestCase):
    def test_real_snes9x_core_exports_a_64k_video_ram_region(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            rom_path = root / "synthetic-snes9x-vram-probe.sfc"
            build_synthetic_snes_rom(rom_path)

            system = stable_retro.get_romfile_system(str(rom_path))
            core_info = stable_retro.get_system_info(system)
            self.assertEqual(str(core_info.get("lib", "")).lower(), "snes9x", core_info)
            core_path = Path(stable_retro.get_core_path(system)).resolve()
            self.assertTrue(core_path.is_file(), core_path)

            emulator = stable_retro.RetroEmulator(str(rom_path))
            try:
                mask = np.zeros(len(core_info["buttons"]), dtype=np.uint8)
                for _ in range(120):
                    emulator.set_button_mask(mask, 0)
                    emulator.step()
                frame = np.asarray(emulator.get_screen(), dtype=np.uint8)
                self.assertEqual(frame.ndim, 3)
                self.assertEqual(frame.shape[2], 3)

                reader = LibretroVideoRamReader(core_path)
                vram = reader.video_ram()
                self.assertEqual(len(vram), 65536)
                self.assertNotEqual(
                    vram[:4],
                    bytes(4),
                    "The synthetic SNES program wrote known values to VRAM; "
                    "the live memory API must return the changed bytes.",
                )

                report = {
                    "status": "passed",
                    "python_version": platform.python_version(),
                    "stable_retro_version": str(stable_retro.__version__).strip(),
                    "core": core_info.get("lib"),
                    "core_version": core_info.get("version"),
                    "core_sha256": hashlib.sha256(core_path.read_bytes()).hexdigest(),
                    "synthetic_rom_sha256": hashlib.sha256(rom_path.read_bytes()).hexdigest(),
                    "framebuffer_shape": list(frame.shape),
                    "frames_advanced": 120,
                    "vram_size_bytes": len(vram),
                    "vram_prefix_hex": vram[:8].hex(),
                    "vram_sha256": hashlib.sha256(vram).hexdigest(),
                    "memory_id": LibretroVideoRamReader.RETRO_MEMORY_VIDEO_RAM,
                }
                print(json.dumps(report, ensure_ascii=False, sort_keys=True))
            finally:
                del emulator


if __name__ == "__main__":
    unittest.main(verbosity=2)
