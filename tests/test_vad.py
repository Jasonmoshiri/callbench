import random
import unittest
from array import array

from callbench.audio import FRAME, FRAME_S, add_noise, frames, voice
from callbench.vad import Vad, segments


def track(*parts):
    """Concatenate (seconds of silence) floats and Utterances into one sample array, with known speech."""
    out, speech = array("h"), []
    for p in parts:
        if isinstance(p, float):
            out += array("h", bytes(2 * int(p * 8000)))
        else:
            t = len(out) / 8000
            speech += [(t + a, t + b) for a, b in p.speech]
            out += p.samples
    return out, speech


class Clean(unittest.TestCase):
    def test_finds_speech_to_the_frame(self):
        rng = random.Random(5)
        samples, truth = track(0.5, voice(rng, 1.5, 150, seed=2), 1.0, voice(rng, 2.0, 115, seed=3), 0.6)
        found = segments(frames(samples))
        self.assertEqual(len(found), 2)
        for (a, b), (ta, tb) in zip(found, truth):
            self.assertLessEqual(abs(a - ta), FRAME_S + 1e-9)
            self.assertLessEqual(abs(b - tb), FRAME_S + 1e-9)

    def test_gaps_between_words_do_not_split_a_sentence(self):
        samples, _ = track(0.3, voice(random.Random(1), 3.0, 205, seed=4), 0.5)
        self.assertEqual(len(segments(frames(samples))), 1)

    def test_a_pause_longer_than_the_hangover_does(self):
        samples, _ = track(0.3, voice(random.Random(1), 3.0, 150, pauses=(0.4,), seed=4), 0.5)
        self.assertEqual(len(segments(frames(samples))), 2)
        self.assertEqual(len(segments(frames(samples), hang_frames=25)), 1)  # a 500 ms hangover bridges it


class Noisy(unittest.TestCase):
    def test_steady_room_sound_is_not_speech(self):
        noise = add_noise(array("h", bytes(2 * FRAME * 400)), random.Random(3), -42)
        self.assertEqual(segments(frames(noise)), [])

    def test_speech_over_room_sound(self):
        rng = random.Random(8)
        samples, truth = track(1.0, voice(rng, 2.0, 150, seed=2), 1.5, voice(rng, 1.2, 205, seed=5), 1.0)
        found = segments(frames(add_noise(samples, random.Random(4), -38)))
        self.assertEqual(len(found), 2)
        for (a, b), (ta, tb) in zip(found, truth):
            self.assertLessEqual(abs(a - ta), 2 * FRAME_S + 1e-9)
            self.assertLessEqual(abs(b - tb), 3 * FRAME_S + 1e-9)

    def test_floor_recovers_when_noise_starts_mid_speech(self):
        # Speech that runs straight into steady noise: the floor learns the noise from the word gaps,
        # so the noise after the speech is not taken for more speech.
        rng = random.Random(2)
        speech = voice(rng, 2.0, 150, seed=2)
        noise = add_noise(array("h", bytes(2 * 8000 * 3)), random.Random(1), -42)
        mixed = add_noise(speech.samples, random.Random(7), -42) + noise
        found = segments(frames(mixed))
        self.assertEqual(len(found), 1)
        self.assertLess(found[0][1], speech.seconds + 0.3)

    def test_one_quiet_frame_does_not_drag_the_floor_down(self):
        noise = frames(add_noise(array("h", bytes(2 * FRAME * 200)), random.Random(5), -42))
        noise[100] = bytes([0xFF]) * FRAME  # a single silent frame in the middle of room sound
        self.assertEqual(segments(noise), [])


class Events(unittest.TestCase):
    def test_start_end_and_restart(self):
        v = Vad()
        loud = frames(voice(random.Random(1), 1.0, 150, seed=2).samples)
        quiet = bytes([0xFF]) * FRAME
        events = [v.push(f) for f in loud]
        self.assertEqual(events.count("start"), 1)
        self.assertTrue(v.speaking)
        v.restart()
        self.assertFalse(v.speaking)
        self.assertEqual(v.quiet_frames, 0)
        for _ in range(3):
            v.push(quiet)
        self.assertEqual(v.quiet_frames, 3)


if __name__ == "__main__":
    unittest.main()
