import hashlib
import fcntl
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from PIL import Image, ImageDraw, ImageFilter
from camera_importer.importer import Config
from camera_importer.review import ReviewStore, scan, sharpness, grouped, preview, ALGORITHM, scan_active


class ReviewTests(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        self.root=Path(temporary.name);self.archive=self.root/'archive';self.archive.mkdir()
        self.store=ReviewStore(self.root/'cache');self.config=Config('TEST',self.archive)
        self.image=Image.new('RGB',(512,512),'white');draw=ImageDraw.Draw(self.image)
        for n in range(16,500,24):draw.line([(n,0),(n,511)],fill='black',width=3)
        self.path=self.archive/'photo.JPG';self.image.save(self.path)

    def snapshot(self):
        return {str(p.relative_to(self.archive)):(hashlib.sha256(p.read_bytes()).hexdigest(),p.stat().st_mtime_ns)
                for p in self.archive.rglob('*') if p.is_file()}

    def test_concurrent_scan_is_blocked(self):
        with (self.store.root/'scan.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            self.assertTrue(scan_active(self.store))
            with self.assertRaisesRegex(RuntimeError,'already running'):scan(self.config,self.store)
        self.assertFalse(scan_active(self.store))

    def test_blur_lowers_score(self):
        sharp=sharpness(self.image);soft=sharpness(self.image.filter(ImageFilter.GaussianBlur(4)))
        self.assertGreater(sharp,soft*10)

    def test_uniform_image_scores_low_without_being_deleted(self):
        self.assertEqual(sharpness(Image.new('RGB',(512,512),'white')),0)

    def test_scan_and_decisions_never_change_archive(self):
        before=self.snapshot();result=scan(self.config,self.store)
        self.assertEqual(result['analyzed'],1)
        self.store.decide(['photo.JPG'],'flagged');self.store.decide(['photo.JPG'],'keep')
        self.assertEqual(self.snapshot(),before)
        self.assertEqual(list(self.archive.iterdir()),[self.path])

    def test_unchanged_files_use_cache_and_keep_decisions(self):
        scan(self.config,self.store);self.store.decide(['photo.JPG'],'keep')
        with patch('camera_importer.review.preview',side_effect=AssertionError('Must not decode cached file')):
            result=scan(self.config,self.store)
        self.assertEqual(result['cached'],1)
        self.assertEqual(self.store.get('photo.JPG')['decision'],'keep')

    def test_changed_files_rescored_and_review_reset(self):
        scan(self.config,self.store);self.store.decide(['photo.JPG'],'keep')
        self.image.filter(ImageFilter.GaussianBlur(4)).save(self.path)
        result=scan(self.config,self.store)
        self.assertEqual(result['analyzed'],1)
        self.assertEqual(self.store.get('photo.JPG')['decision'],'unreviewed')

    def test_raw_jpeg_pair_decisions_and_filtering(self):
        self.store.put('day/DSC1.ARW','a',10,None);self.store.put('day/DSC1.JPG','b',20,None)
        self.store.put('other/DSC1.JPG','c',30,None)
        groups=grouped(self.store.rows(),100)
        self.assertEqual(len(groups),2);self.assertEqual(len(groups[0]['members']),2)
        self.store.decide([m['path'] for m in groups[0]['members']],'keep')
        self.assertEqual(len(grouped(self.store.rows(),100)),1)
        self.store.decide(['day/DSC1.ARW','day/DSC1.JPG'],'flagged')
        self.assertEqual(len(grouped(self.store.rows(),0,'flagged')),1)

    def test_removed_decision_hides_from_every_filter(self):
        self.store.put('day/DSC1.ARW','a',10,None);self.store.put('day/DSC1.JPG','b',20,None)
        self.store.put('other/DSC1.JPG','c',30,None)
        self.store.decide(['day/DSC1.ARW','day/DSC1.JPG'],'removed')
        for mode in ('candidates','all','flagged','errors'):
            keys=[g['key'] for g in grouped(self.store.rows(),100,mode)]
            self.assertNotIn('day/DSC1',keys)
        self.store.decide(['day/DSC1.ARW','day/DSC1.JPG'],'unreviewed')
        self.assertEqual(len(grouped(self.store.rows(),100,'candidates')),2)

    def test_deleted_files_leave_the_index_after_a_full_scan(self):
        self.store.put('day/DSC1.JPG','a',10,None)
        self.store.decide(['day/DSC1.JPG'],'removed')
        self.assertEqual(grouped(self.store.rows(),100,'all'),[])
        self.assertEqual(grouped(self.store.rows(),100,'flagged'),[])
        # A rescan reconciles: the file is gone from disk, so the index row disappears.
        self.path.unlink()
        result=scan(self.config,self.store)
        self.assertEqual(result['total'],0)
        self.assertEqual(self.store.rows(),[])

    def test_threshold_persists(self):
        self.store.threshold(42)
        self.assertEqual(ReviewStore(self.store.root).threshold(),42)
        with self.assertRaises(ValueError):self.store.threshold(-1)

    def test_cancel_preserves_previous_index(self):
        scan(self.config,self.store);self.path.unlink()
        (self.archive/'new.JPG').write_bytes(b'bad')
        cancel=threading.Event();cancel.set()
        result=scan(self.config,self.store,cancel)
        self.assertEqual(result['state'],'cancelled')
        self.assertEqual(len(self.store.rows()),1)

    def test_missing_files_not_shown_after_full_scan(self):
        scan(self.config,self.store);self.path.unlink();scan(self.config,self.store)
        self.assertEqual(self.store.rows(),[])

    def test_bad_file_is_recorded_as_error_not_blur(self):
        self.path.write_bytes(b'broken')
        result=scan(self.config,self.store)
        self.assertEqual(result['errors'],1);self.assertTrue(self.path.exists())
        self.assertIsNone(self.store.get('photo.JPG')['score'])
        self.assertEqual(grouped(self.store.rows(),100),[])
        self.assertEqual(len(grouped(self.store.rows(),100,'errors')),1)

    def test_missing_raw_dependency_is_explicit(self):
        raw=self.archive/'photo.ARW';raw.write_bytes(b'RAW')
        with patch('camera_importer.review.shutil.which',return_value=None):
            with self.assertRaisesRegex(RuntimeError,'exiftool'):preview(raw)

    def test_raw_preview_extraction_is_read_only(self):
        raw=self.archive/'photo.ARW'
        exif=Image.Exif();exif[274]=1;raw.write_bytes(exif.tobytes()[6:])
        data=io.BytesIO();self.image.save(data,format='JPEG')
        result=type('Result',(),{'returncode':0,'stdout':data.getvalue()})()
        with patch('camera_importer.review.shutil.which',return_value='/bin/exiftool'),patch('camera_importer.review.subprocess.run',return_value=result) as run:
            image=preview(raw)
        self.assertEqual(image.size,(512,512))
        self.assertEqual(run.call_args.args[0][1:3],['-b','-JpgFromRaw'])
        self.assertNotIn('-w',run.call_args.args[0])

    def test_cache_inside_archive_refused(self):
        with self.assertRaisesRegex(ValueError,'outside'):
            scan(self.config,ReviewStore(self.archive/'cache'))

    def test_algorithm_version_invalidates_cache(self):
        scan(self.config,self.store)
        with self.store.connect() as con:con.execute("UPDATE photos SET algorithm='old'")
        self.assertEqual(scan(self.config,self.store)['analyzed'],1)

    def test_source_mutation_during_scoring_not_cached(self):
        decode=preview
        def change(path):
            result=decode(path);path.write_bytes(b'changed externally');return result
        with patch('camera_importer.review.preview',side_effect=change):result=scan(self.config,self.store)
        self.assertEqual(result['errors'],1);self.assertIsNone(self.store.get('photo.JPG')['score'])

    def test_symlink_and_hidden_photos_are_skipped(self):
        (self.archive/'link.JPG').symlink_to(self.path)
        self.image.save(self.archive/'.hidden.JPG')
        self.assertEqual(scan(self.config,self.store)['total'],1)

if __name__=='__main__':unittest.main()
