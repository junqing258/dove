import array
import math
import sys
import tempfile
import unittest
import wave
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from dove import AUDIO_BYTES_PER_FRAME, AUDIO_RATE, create_narration, decode_pcm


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

if __name__=='__main__': unittest.main()
