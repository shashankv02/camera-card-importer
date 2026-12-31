import contextlib
import datetime as dt
import fcntl
import io
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from PIL import Image
from camera_importer import cli, importer
from camera_importer.importer import Config
from camera_importer.service import unit_text


class ImportTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.root=Path(temp.name); self.card=self.root/'card'; self.source=self.card/'DCIM'
        self.source.mkdir(parents=True)
        self.config=Config('TEST-UUID',self.root/'archive',reserve_bytes=0)
        self.day=dt.date(2024,2,3); self.path=self.source/'DSC0001.JPG'

    def photo(self,path=None,date='2024:02:03 12:34:56',format='JPEG'):
        path=path or self.path; exif=Image.Exif()
        if date is not None: exif[34665]={36867:date}
        Image.new('RGB',(3,3),'red').save(path,format=format,exif=exif)
        return path

    def run_import(self,execute=False):
        with patch.object(cli,'find_card',return_value=self.card),contextlib.redirect_stdout(io.StringIO()):
            return cli.import_card(self.config,execute)

    def move(self):
        return importer.transfer(self.path,self.day,replace(self.config,remove_originals=True))

    def test_jpeg_date(self):
        self.assertEqual(importer.capture_date(self.photo()),self.day)

    def test_arw_metadata_path_with_synthetic_tiff(self):
        path=self.source/'RAW.ARW'
        exif=Image.Exif();exif[34665]={36867:'2024:02:03 12:34:56'}
        path.write_bytes(exif.tobytes()[6:])  # EXIF's embedded TIFF, no camera image data
        self.assertEqual(importer.capture_date(path),self.day)

    def test_preview_no_writes(self):
        self.photo(); self.assertEqual(self.run_import(),0)
        self.assertFalse(self.config.destination.exists()); self.assertTrue(self.path.exists())

    def test_default_keeps_original(self):
        self.photo(); self.assertEqual(self.run_import(True),0)
        self.assertTrue(self.path.exists())
        self.assertTrue((self.config.destination/'2024/2024-02-03/DSC0001.JPG').exists())

    def test_move_and_rerun(self):
        self.photo(); original=self.path.read_bytes()
        self.config=replace(self.config,remove_originals=True)
        self.assertEqual(self.run_import(True),0); self.assertFalse(self.path.exists())
        self.assertEqual(self.run_import(True),0)
        targets=list(self.config.destination.rglob('*.JPG'))
        self.assertEqual(len(targets),1); self.assertEqual(targets[0].read_bytes(),original)

    def test_resume_after_copy(self):
        self.photo(); first=importer.transfer(self.path,self.day,self.config)
        self.assertEqual(first,self.move()); self.assertFalse(self.path.exists())
        self.assertEqual(len(list(first.parent.glob('*.JPG'))),1)

    def test_collision_keeps_both(self):
        self.path.write_bytes(b'first'); first=importer.transfer(self.path,self.day,self.config)
        self.path.write_bytes(b'second'); second=self.move()
        self.assertNotEqual(first,second)
        self.assertEqual(first.read_bytes(),b'first'); self.assertEqual(second.read_bytes(),b'second')

    def test_corrupted_copy_retains_source(self):
        self.path.write_bytes(b'original')
        with patch.object(importer.shutil,'copyfileobj',side_effect=lambda src,dst,size:dst.write(b'bad')):
            with self.assertRaisesRegex(RuntimeError,'verification'):self.move()
        self.assertEqual(self.path.read_bytes(),b'original')
        self.assertFalse(list(self.config.destination.rglob('*.JPG')))

    def test_source_changes_during_copy(self):
        self.path.write_bytes(b'original'); copy=importer.shutil.copyfileobj
        def change(src,dst,size):
            copy(src,dst,size); self.path.write_bytes(b'changed')
        with patch.object(importer.shutil,'copyfileobj',side_effect=change):
            with self.assertRaisesRegex(RuntimeError,'Source changed'):self.move()
        self.assertEqual(self.path.read_bytes(),b'changed')

    def test_interrupted_publication_retains_source(self):
        self.path.write_bytes(b'original')
        with patch.object(importer.os,'link',side_effect=OSError('interrupted')):
            with self.assertRaises(OSError):self.move()
        self.assertTrue(self.path.exists()); self.assertFalse(list(self.config.destination.rglob('.import-*')))

    def test_audit_failure_retains_source(self):
        self.path.write_bytes(b'original')
        with patch.object(importer,'record',side_effect=OSError('disk full')):
            with self.assertRaises(OSError):self.move()
        self.assertTrue(self.path.exists())

    def test_space_reserve_retains_source(self):
        self.path.write_bytes(b'original'); self.config=replace(self.config,reserve_bytes=10**30)
        with self.assertRaisesRegex(RuntimeError,'space'):self.move()
        self.assertTrue(self.path.exists())

    def test_symlink_target_refused(self):
        self.path.write_bytes(b'original'); folder=self.config.destination/'2024/2024-02-03';folder.mkdir(parents=True)
        victim=self.root/'untouched';victim.write_bytes(b'untouched');(folder/self.path.name).symlink_to(victim)
        with self.assertRaises(ValueError):self.move()
        self.assertEqual(victim.read_bytes(),b'untouched');self.assertTrue(self.path.exists())

    def test_symlink_date_directory_refused(self):
        self.path.write_bytes(b'original');self.config.destination.mkdir()
        outside=self.root/'outside';outside.mkdir();(self.config.destination/'2024').symlink_to(outside,target_is_directory=True)
        with self.assertRaises(ValueError):self.move()
        self.assertEqual(list(outside.iterdir()),[])

    def test_hidden_and_symlink_files_excluded(self):
        self.photo();self.photo(self.source/'.hidden.JPG');(self.source/'link.JPG').symlink_to(self.path)
        hidden=self.source/'.Trash';hidden.mkdir();self.photo(hidden/'old.JPG')
        self.assertEqual(list(importer.photos(self.source,self.config.extensions)),[self.path])

    def test_overlapping_source_destination_refused(self):
        with self.assertRaises(ValueError):
            importer.source_directory(self.card,replace(self.config,destination=self.card/'archive'))

    def test_concurrent_import_excluded(self):
        self.photo();self.config.destination.mkdir()
        with (self.config.destination/'.import.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            self.assertEqual(self.run_import(True),0)
            self.assertFalse(list(self.config.destination.rglob('*.JPG')))

    def test_missing_date_retained(self):
        self.photo(date=None);self.config=replace(self.config,remove_originals=True)
        self.assertEqual(self.run_import(True),2);self.assertTrue(self.path.exists())

    def test_card_discovery(self):
        data={'blockdevices':[{'uuid':None,'children':[{'uuid':'test-uuid','mountpoints':[str(self.card)]}]}]}
        with patch.object(importer.subprocess,'run') as run:
            run.return_value.stdout=json.dumps(data)
            self.assertEqual(importer.find_card('TEST-UUID'),self.card)
            self.assertIsNone(importer.find_card('other'))

    def test_ambiguous_card_refused(self):
        with patch.object(importer.subprocess,'run') as run:
            run.return_value.stdout=json.dumps({'blockdevices':[{'uuid':'x','mountpoints':['/a','/b']}]})
            with self.assertRaises(ValueError):importer.find_card('x')

    def test_config_validation(self):
        path=self.root/'config.json';good={'card_uuid':'x','destination':str(self.root/'archive')}
        for field,value in [('remove_originals','false'),('source_subdirectory','../'),('reserve_bytes',-1),
                            ('destination','relative'),('extensions',['.exe']),('unknown',True),
                            ('source_path',''),('source_path',5)]:
            path.write_text(json.dumps({**good,field:value}))
            with self.assertRaises(ValueError):Config.load(path)
        path.write_text(json.dumps(good));self.assertFalse(Config.load(path).remove_originals)

    def test_source_path_folder_import(self):
        # Folder-source mode: import from an explicit directory, no card scan.
        source=self.root/'staging';source.mkdir()
        self.photo(source/'DSC0001.JPG')
        config=Config('TEST',self.root/'archive',source_path=str(source),remove_originals=True,reserve_bytes=0)
        self.assertEqual(self.run_import_with(config,True),0)
        self.assertFalse((source/'DSC0001.JPG').exists())
        self.assertTrue((self.root/'archive/2024/2024-02-03/DSC0001.JPG').exists())

    def test_source_path_missing_directory_is_noop(self):
        config=Config('TEST',self.root/'archive',source_path=str(self.root/'missing'),
                      remove_originals=True,reserve_bytes=0)
        self.assertEqual(self.run_import_with(config,True),0)
        self.assertFalse(self.config.destination.exists())

    def test_no_auto_delete_folder_keeps_original(self):
        # A 'no_auto_delete' folder under the source is imported but its
        # originals are preserved, so an rsync mirror stays intact.
        source=self.root/'staging';(source/'no_auto_delete').mkdir(parents=True)
        self.photo(source/'no_auto_delete/DSC0001.JPG')
        self.photo(source/'DSC0002.JPG')
        config=Config('TEST',self.root/'archive',source_path=str(source),
                      remove_originals=True,reserve_bytes=0)
        self.assertEqual(self.run_import_with(config,True),0)
        self.assertTrue((source/'no_auto_delete/DSC0001.JPG').exists())
        self.assertFalse((source/'DSC0002.JPG').exists())
        self.assertTrue((self.root/'archive/2024/2024-02-03/DSC0001.JPG').exists())
        self.assertTrue((self.root/'archive/2024/2024-02-03/DSC0002.JPG').exists())

    def test_source_path_overlapping_destination_refused(self):
        source=self.root/'staging';source.mkdir()
        config=Config('TEST',source,source_path=str(source),reserve_bytes=0)
        with self.assertRaises(ValueError):
            self.run_import_with(config,True)

    def run_import_with(self,config,execute):
        with patch.object(cli,'find_card',side_effect=AssertionError('folder mode must not scan for cards')), \
             contextlib.redirect_stdout(io.StringIO()):
            return cli.import_card(config,execute)

    def test_service_quoting_and_interval(self):
        service,timer=unit_text(Path('/tmp/a b%$c/config.json'),30,'/opt/venv/bin/python')
        self.assertIn('a b%%$$c',service);self.assertIn('--execute',service)
        self.assertIn('OnUnitInactiveSec=30s',timer)
        with self.assertRaises(ValueError):unit_text(Path('/tmp/config'),0)

if __name__=='__main__':unittest.main()
