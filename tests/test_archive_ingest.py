#!/usr/bin/env python3
"""Pruebas unitarias de la lógica pura de files/multimedia/archive-ingest.py.

Se ejecutan en local con: python3 -m unittest discover -s tests -v
No requieren clúster, red ni herramientas externas.
"""

import importlib.util
import os
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "files/multimedia/archive-ingest.py"
spec = importlib.util.spec_from_file_location("archive_ingest", SCRIPT)
ai = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ai)


class ReleaseNamesTest(unittest.TestCase):
    def test_movie_with_bracket_year(self):
        self.assertEqual(
            ai.parse_release_name("The.Matrix.1999.1080p.BluRay.x264"),
            ("The Matrix", "1999"),
        )

    def test_movie_with_tag_after_year(self):
        # Mismo comportamiento que amule-inbox-router: tras el año, corta en token técnico.
        self.assertEqual(
            ai.parse_release_name("Dire Straits - Brothers In Arms (1985) [MP3 320Kbps]"),
            ("Dire Straits Brothers In Arms", "1985"),
        )

    def test_movie_stop_at_tech_token(self):
        self.assertEqual(
            ai.parse_release_name("Interstellar.2014.2160p.UHD.BluRay.REMUX"),
            ("Interstellar", "2014"),
        )

    def test_series_episode_sxxexx(self):
        self.assertEqual(
            ai.find_episode("Breaking.Bad.S01E02.720p.HDTV.x264"),
            ("Breaking Bad", 1, 2),
        )

    def test_series_episode_alt(self):
        self.assertEqual(
            ai.find_episode("The Wire Temporada 3 Episodio 05"),
            ("The Wire", 3, 5),
        )

    def test_series_episode_xx(self):
        self.assertEqual(
            ai.find_episode("Dark.1x07.1080p.WEB-DL"),
            ("Dark", 1, 7),
        )

    def test_movie_has_no_episode(self):
        self.assertIsNone(ai.find_episode("The Matrix (1999).1080p.BluRay"))


class ArchiveGroupsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.old_inboxes = ai.INBOXES
        ai.INBOXES = [self.root]

    def tearDown(self):
        ai.INBOXES = self.old_inboxes
        self.tmp.cleanup()

    def test_rar_with_volumes(self):
        primary = self.root / "Album.rar"
        vol0 = self.root / "Album.r00"
        vol1 = self.root / "Album.r01"
        for p in (primary, vol0, vol1):
            p.touch()
        groups = ai.find_groups()
        self.assertEqual(len(groups), 1)
        entry = next(iter(groups.values()))
        self.assertEqual(entry["primary"], primary)
        self.assertEqual(sorted(entry["parts"]), [0, 1, 2])
        self.assertEqual(ai.check_parts(entry)[1], None)

    def test_part01_rar_sequence(self):
        for n in (1, 2, 3):
            (self.root / "Serie.part{:02d}.rar".format(n)).touch()
        groups = ai.find_groups()
        entry = next(iter(groups.values()))
        self.assertEqual(sorted(entry["parts"]), [0, 1, 2])
        self.assertEqual(entry["primary"].name, "Serie.part01.rar")

    def test_split_zip_001(self):
        for n in (1, 2):
            (self.root / "Pelicula.zip.{:03d}".format(n)).touch()
        groups = ai.find_groups()
        entry = next(iter(groups.values()))
        self.assertEqual(sorted(entry["parts"]), [0, 1])
        self.assertEqual(entry["primary"].name, "Pelicula.zip.001")

    def test_missing_volume_detected(self):
        (self.root / "Album.rar").touch()
        (self.root / "Album.r02").touch()
        groups = ai.find_groups()
        entry = next(iter(groups.values()))
        _, error = ai.check_parts(entry)
        self.assertIn("faltan partes", error)

    def test_incomplete_part_sibling(self):
        done = self.root / "Pelicula.rar"
        done.touch()
        (self.root / "Pelicula.rar.part").touch()
        self.assertTrue(ai.is_incomplete_sibling(done))

    def test_incomplete_qbittorrent_sibling(self):
        done = self.root / "Pelicula.7z"
        done.touch()
        (self.root / "Pelicula.7z.!qB").touch()
        self.assertTrue(ai.is_incomplete_sibling(done))

    def test_unrelated_part_does_not_block(self):
        done = self.root / "Ana.Belen.-.La.Muralla.rar"
        done.touch()
        (self.root / "a.part").touch()
        self.assertFalse(ai.is_incomplete_sibling(done))

    def test_skip_hidden_and_symlinks(self):
        (self.root / ".hidden.zip").touch()
        (self.root / "real.zip").touch()
        (self.root / "link.zip").symlink_to(self.root / "real.zip")
        groups = ai.find_groups()
        self.assertEqual(len(groups), 1)
        self.assertEqual(next(iter(groups.values()))["primary"].name, "real.zip")


class Id3Test(unittest.TestCase):
    def _frame(self, frame_id, text, encoding=3):
        body = bytes([encoding]) + text.encode("utf-8")
        return frame_id + len(body).to_bytes(4, "big") + b"\x00\x00" + body

    def test_read_id3v2(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "track.mp3"
            frames = self._frame(b"TPE1", "The Beatles") + self._frame(b"TALB", "Abbey Road")
            size = len(frames)
            syncsafe = bytes([
                (size >> 21) & 0x7F, (size >> 14) & 0x7F,
                (size >> 7) & 0x7F, size & 0x7F,
            ])
            path.write_bytes(b"ID3\x03\x00\x00" + syncsafe + frames + b"\x00" * 64)
            self.assertEqual(ai.read_id3v2(path), {"artist": "The Beatles", "album": "Abbey Road"})
            artist, album, origin = ai.audio_tags(path, "CD1")
            self.assertEqual((artist, album, origin), ("The Beatles", "Abbey Road", "tags"))

    def test_read_id3v1(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "track.mp3"
            tag = (b"TAG" + b"Song".ljust(30) + b"Queen".ljust(30)
                   + b"News of the World".ljust(30) + b"1989" + b"\x00" * 30 + b"\x00")
            self.assertEqual(len(tag), 128)
            path.write_bytes(b"\x00" * 200 + tag)
            self.assertEqual(ai.read_id3v1(path)["artist"], "Queen")
            self.assertEqual(ai.read_id3v1(path)["album"], "News of the World")

    def test_filename_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Katy Perry - Roar.mp3"
            path.write_bytes(b"\x00" * 100)
            artist, album, origin = ai.audio_tags(path, "Greatest Hits")
            self.assertEqual(artist, "Katy Perry")
            self.assertEqual(album, "Greatest Hits")
            self.assertEqual(origin, "filename")


class ClassifyVideoTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.old = (ai.MOVIES_ROOT, ai.TV_ROOT, ai.MUSIC_ROOT, ai.STAGE)
        ai.MOVIES_ROOT = self.root / "movies"
        ai.TV_ROOT = self.root / "tv"
        ai.MUSIC_ROOT = self.root / "music"
        ai.STAGE = self.root / "stage"

    def tearDown(self):
        ai.MOVIES_ROOT, ai.TV_ROOT, ai.MUSIC_ROOT, ai.STAGE = self.old
        self.tmp.cleanup()

    def test_series_inside_stage_wrapper_keeps_clean_title(self):
        # El dir de stage (g-<hash>) y el envoltorio del release no deben
        # contaminar el nombre de la serie (regresión observada en clúster).
        video = self.root / "stage" / "g-748b0e8a0c0a" / "pkg2" / "Breaking.Bad.S01E02.720p.HDTV.x264.mkv"
        video.parent.mkdir(parents=True)
        video.write_bytes(b"video")
        stats = {"moved": 0, "deleted": 0}
        ai.classify_and_move(video.parent.parent, stats)
        expected = self.root / "tv" / "Breaking Bad" / "Season 01" / "Breaking Bad - S01E02.mkv"
        self.assertTrue(expected.is_file())
        self.assertEqual(stats["moved"], 1)


class ClassifyAudioTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.old = (ai.MOVIES_ROOT, ai.TV_ROOT, ai.MUSIC_ROOT, ai.STAGE)
        ai.MOVIES_ROOT = self.root / "movies"
        ai.TV_ROOT = self.root / "tv"
        ai.MUSIC_ROOT = self.root / "music"
        ai.STAGE = self.root / "stage"

    def tearDown(self):
        ai.MOVIES_ROOT, ai.TV_ROOT, ai.MUSIC_ROOT, ai.STAGE = self.old
        self.tmp.cleanup()

    def test_untagged_flac_uses_release_name_not_stage_hash(self):
        # Un FLAC sin ID3 no debe acabar en 'Unknown Artist/g-<hash>/'.
        audio = self.root / "stage" / "g-e4a6e7df3c0d" / "_TDSOTM.flac"
        audio.parent.mkdir(parents=True)
        audio.write_bytes(b"\x00" * 200)
        stats = {"moved": 0, "deleted": 0}
        release = "Pink Floyd - Dark Side Of The Moon (Sacd 5.1 To Stereo Mix 24Bit 96Khz)"
        ai.classify_and_move(audio.parent.parent, stats, release)
        expected = (
            self.root / "music" / "Pink Floyd"
            / "Dark Side Of The Moon (Sacd 5.1 To Stereo Mix 24Bit 96Khz)"
            / "_TDSOTM.flac"
        )
        self.assertTrue(expected.is_file())
        self.assertNotIn("g-e4a6e7df3c0d", str(expected))
        self.assertEqual(stats["moved"], 1)


if __name__ == "__main__":
    unittest.main()
