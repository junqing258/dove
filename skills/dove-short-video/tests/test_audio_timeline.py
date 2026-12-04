import array
import math
import sys
import tempfile
import unittest
import wave
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from dove import AUDIO_BYTES_PER_FRAME, AUDIO_RATE, create_narration, decode_pcm
import dove


def write_tone(path, seconds, amplitude=6000, frequency=440):
    frames=int(seconds*AUDIO_RATE);data=array.array('h')
    for j in range(frames):
        value=int(amplitude*math.sin(2*math.pi*frequency*j/AUDIO_RATE))
        data.extend((value,value))
    with wave.open(str(path),'wb') as f:
        f.setnchannels(2);f.setsampwidth(2);f.setframerate(AUDIO_RATE);f.writeframes(data.tobytes())
    return frames


class AudioTimelineTests(unittest.TestCase):
    def test_all_samples_and_tail_survive_normalization(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); rows=[]; total=0
            for i,n in enumerate((12341,15071,19323)):
                path=root/f'{i}.wav'
                data=array.array('h')
                for j in range(n):
                    value=int(6000*math.sin(2*math.pi*440*j/AUDIO_RATE))
                    data.extend((value,value))
                with wave.open(str(path),'wb') as f:
                    f.setnchannels(2);f.setsampwidth(2);f.setframerate(AUDIO_RATE);f.writeframes(data.tobytes())
                rows.append({'id':str(i),'audio':str(path),'samples':n});total+=n
            out=root/'normalized.wav'
            self.assertEqual(create_narration(rows,out),total)
            result=decode_pcm(out)
            self.assertEqual(len(result)//AUDIO_BYTES_PER_FRAME,total)
            tail=array.array('h');tail.frombytes(result[-AUDIO_RATE//10*AUDIO_BYTES_PER_FRAME:])
            self.assertGreater(max(map(abs,tail)),100)
    def test_changed_sample_count_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'audio.wav'
            with wave.open(str(p),'wb') as f:
                f.setnchannels(2);f.setsampwidth(2);f.setframerate(AUDIO_RATE);f.writeframes(b'\0'*4000)
            with self.assertRaisesRegex(ValueError,'sample count changed'):
                create_narration([{'id':'x','audio':str(p),'samples':999}],Path(tmp)/'output.wav')

    def test_loudnorm_measure_and_second_pass_parameters(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'tone.wav';frames=write_tone(p,3)
            measure=dove.loudnorm_measure(p,frames)
            self.assertIsNotNone(measure)
            self.assertEqual(set(measure),{'measured_I','measured_TP','measured_LRA','measured_thresh','offset'})
            filter=dove.loudnorm_second_pass(measure)
            self.assertIn('linear=true',filter)
            for key in measure: self.assertIn(key+'=',filter)
            self.assertNotIn('nan',filter)
            self.assertNotIn('inf',filter)

    def test_short_or_silent_material_skips_two_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            short=Path(tmp)/'short.wav';write_tone(short,0.1)
            self.assertIsNone(dove.loudnorm_measure(short,int(0.1*AUDIO_RATE)))
            silent=Path(tmp)/'silent.wav';write_tone(silent,2,amplitude=0)
            self.assertIsNone(dove.loudnorm_measure(silent,2*AUDIO_RATE))
            # 回退单遍仍须保留采样数与尾部。
            out=Path(tmp)/'out.wav'
            frames=create_narration([{'id':'x','audio':str(silent),'samples':2*AUDIO_RATE}],out)
            self.assertEqual(frames,2*AUDIO_RATE)
            self.assertEqual(len(decode_pcm(out))//AUDIO_BYTES_PER_FRAME,2*AUDIO_RATE)

if __name__=='__main__': unittest.main()
