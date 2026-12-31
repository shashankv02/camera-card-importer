import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, call
from PIL import Image
from camera_importer.cli import import_card
from camera_importer.importer import Config
from camera_importer.progress import Progress, presentation
from camera_importer.indicator import control, unit_states
from camera_importer.service import indicator_unit_text


class ProgressTests(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        self.root=Path(temporary.name);self.progress=Progress(self.root/'state/status.json')

    def test_atomic_status_roundtrip(self):
        self.progress.update(state='running',total=4,done=2,skipped=0)
        data=Progress.read(self.progress.path)
        self.assertEqual(data['done'],2)
        self.assertEqual(list(self.progress.path.parent.glob('.status-*')),[])
        self.assertEqual(presentation(data)['label'],'50%')

    def test_finished_status_preserves_counts(self):
        self.progress.update(total=4,done=4,current_file='photo.jpg')
        self.progress.finish()
        self.assertEqual(self.progress.data['done'],4)
        self.assertEqual(self.progress.data['current_file'],'')
        self.assertIn('finished_at',self.progress.data)

    def test_corrupt_status_does_not_crash_indicator(self):
        self.progress.path.parent.mkdir(parents=True)
        self.progress.path.write_text('{broken')
        self.assertEqual(Progress.read(self.progress.path),{})

    def test_dead_worker_not_shown_as_running(self):
        view=presentation({'state':'running','total':4,'done':2},active=False)
        self.assertEqual(view['state'],'interrupted')

    def test_pause_and_skips_are_visible(self):
        self.assertEqual(presentation({'state':'running'},active=False,paused=True)['state'],'paused')
        view=presentation({'state':'running','total':4,'done':2,'skipped':1})
        self.assertEqual(view['fraction'],0.75)
        self.assertEqual(view['title'],'2 of 4 photos verified')

    def test_progress_during_real_import(self):
        card=self.root/'card';source=card/'DCIM';source.mkdir(parents=True)
        exif=Image.Exif();exif[34665]={36867:'2024:02:03 12:34:56'}
        Image.new('RGB',(3,3)).save(source/'photo.jpg',exif=exif)
        config=Config('TEST',self.root/'archive',remove_originals=True,reserve_bytes=0)
        phases=[];update=self.progress.update
        def track(**kw):
            if 'phase' in kw:phases.append(kw['phase'])
            update(**kw)
        with patch('camera_importer.cli.find_card',return_value=card),patch.object(self.progress,'update',side_effect=track),contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(import_card(config,True,self.progress),0)
            finished=self.progress.data['finished_at']
            self.assertEqual(import_card(config,True,self.progress),0)
        self.assertEqual(self.progress.data['finished_at'],finished)
        self.assertEqual(self.progress.data['state'],'complete')
        self.assertEqual(self.progress.data['done'],1)
        self.assertIn('Verifying copy',phases)
        self.assertIn('Removing verified original',phases)
        self.assertFalse((source/'photo.jpg').exists())

    def test_no_card_status(self):
        with patch('camera_importer.cli.find_card',return_value=None),contextlib.redirect_stdout(io.StringIO()):
            import_card(Config('TEST',self.root/'archive'),True,self.progress)
        self.assertEqual(self.progress.data['state'],'waiting')
        self.assertFalse((self.root/'archive').exists())

    def test_pause_stops_timer_before_worker(self):
        with patch('camera_importer.indicator.subprocess.run') as run:
            control('pause')
        self.assertEqual([c.args[0] for c in run.call_args_list],[
            ['systemctl','--user','disable','--now','camera-card-importer.timer'],
            ['systemctl','--user','stop','camera-card-importer.service']])

    def test_resume_enables_timer_and_starts_worker(self):
        with patch('camera_importer.indicator.subprocess.run') as run:
            control('resume')
        self.assertIn('enable',run.call_args_list[0].args[0])
        self.assertIn('--no-block',run.call_args_list[1].args[0])

    def test_import_once_does_not_enable_timer(self):
        with patch('camera_importer.indicator.subprocess.run') as run:control('import')
        self.assertEqual(run.call_count,1)
        self.assertNotIn('enable',run.call_args.args[0])

    def test_unit_states(self):
        with patch('camera_importer.indicator.subprocess.run') as run:
            run.side_effect=[type('R',(),{'stdout':'activating\n'})(),type('R',(),{'stdout':'active\n'})(),
                            type('R',(),{'stdout':'inactive\n'})()]
            self.assertEqual(unit_states(),(True,True))
            # The staging timer alone keeps the indicator active too.
            run.side_effect=[type('R',(),{'stdout':'inactive\n'})(),type('R',(),{'stdout':'inactive\n'})(),
                            type('R',(),{'stdout':'active\n'})()]
            self.assertEqual(unit_states()[0],True)

    def test_indicator_uses_graphical_session(self):
        unit=indicator_unit_text(Path('/tmp/config.json'),'/opt/app/bin/python')
        self.assertIn('PartOf=graphical-session.target',unit)
        self.assertIn('-m camera_importer indicator',unit)

if __name__=='__main__':unittest.main()
