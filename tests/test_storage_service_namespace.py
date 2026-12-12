"""Real directory FDs with bounded synthetic kernel/udev metadata, not mount evidence."""
import importlib.util
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location('db_service_storage', Path(__file__).resolve().parents[1] / 'bootstrap/storage-layout.py')
M = importlib.util.module_from_spec(SPEC); SPEC.loader.exec_module(M)
UUID = '11111111-1111-1111-1111-111111111111'


class StorageServiceNamespaceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='db-service.'); self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name); self.namespace = self.root/'namespace'; self.namespace.mkdir()
        self.fd = os.open(self.namespace, os.O_RDONLY | os.O_DIRECTORY); self.addCleanup(os.close, self.fd)
        self.mount_id = re.search(r'(?m)^mnt_id:\s+(\d+)$', Path('/proc/self/fdinfo', str(self.fd)).read_text())[1]
        dev = os.fstat(self.fd).st_dev; self.device = f'{os.major(dev)}:{os.minor(dev)}'
        self.mountinfo = self.root/'mountinfo'; self.udev = self.root/'udev'; self.udev.mkdir(mode=0o755)
        self.record = self.udev/('b'+self.device); self.record.write_text('E:ID_FS_UUID='+UUID+'\nE:ID_FS_USAGE=filesystem\n'); self.record.chmod(0o644)
        for name, value in [('MOUNTINFO',self.mountinfo),('UDEV',self.udev),('CONFIG_OWNER',os.geteuid())]:
            p = patch.object(M,name,value); p.start(); self.addCleanup(p.stop)
        self.value = dict(backupRoot=str(self.namespace), backup=dict(mountPoint=str(self.root),filesystemUuid=UUID))
        self.row()

    def row(self, *, source='/', mount=None, device=None, fstype='ext4', options='ro'):
        self.mountinfo.write_text(f'{self.mount_id} 1 {device or self.device} {source} {mount or self.root} {options} - {fstype} /dev/qa rw\n')

    def check(self): M.attest_namespace(self.value,'backup',self.fd)

    def test_original_mount_and_exact_readonly_or_writable_service_bind_are_accepted(self):
        self.check()
        for options in ['ro','rw']:
            self.row(source='/namespace',mount=self.namespace,options=options); self.check()

    def test_foreign_subtree_bind_on_same_device_is_refused(self):
        self.row(source='/foreign',mount=self.namespace)
        with self.assertRaisesRegex(M.Rejected,'MOUNT_CHANGED'): self.check()

    def test_wrong_device_and_unsupported_filesystem_are_refused(self):
        for args in [dict(device='1:2'),dict(fstype='overlay'),dict(mount=self.root/'foreign')]:
            self.row(**args)
            with self.assertRaises(M.Rejected): self.check()

    def test_uuid_duplicate_usage_and_foreign_uuid_are_refused(self):
        for text in ['E:ID_FS_UUID='+UUID+'\nE:ID_FS_UUID='+UUID+'\nE:ID_FS_USAGE=filesystem\n',
                     'E:ID_FS_UUID='+UUID+'\nE:ID_FS_USAGE=filesystem\nE:ID_FS_USAGE=filesystem\n',
                     'E:ID_FS_UUID=22222222-2222-2222-2222-222222222222\nE:ID_FS_USAGE=filesystem\n']:
            self.record.write_text(text)
            with self.assertRaisesRegex(M.Rejected,'DEVICE_CHANGED'): self.check()

    def test_missing_or_duplicate_mount_id_is_refused(self):
        original = self.mountinfo.read_text()
        for text in ['', original+original, 'x'* (1024*1024+1)]:
            self.mountinfo.write_text(text)
            with self.assertRaisesRegex(M.Rejected,'MOUNT_CHANGED'): self.check()

    def test_missing_linked_or_writable_udev_metadata_is_refused(self):
        self.record.chmod(0o666)
        with self.assertRaisesRegex(M.Rejected,'METADATA_UNSAFE'): self.check()
        self.record.chmod(0o644); saved=self.record.with_suffix('.saved'); self.record.rename(saved)
        with self.assertRaises(FileNotFoundError): self.check()
        self.record.symlink_to(saved)
        with self.assertRaises(OSError): self.check()

    def test_pinned_namespace_disappearance_never_uses_ancestor_discovery(self):
        value = dict(self.value, mode='local-retention',runtimeRoot=str(self.namespace),runtime=self.value['backup'],
                     namespaceInodes=dict(runtime=os.fstat(self.fd).st_ino,backup=os.fstat(self.fd).st_ino),directoryInodes={})
        with patch.object(M,'persistent_mount'), patch.object(M,'observe',side_effect=AssertionError('no fallback')):
            M.attest(value)
            held=self.namespace.with_name('held');self.namespace.rename(held)
            with self.assertRaises(FileNotFoundError): M.attest(value)
            self.namespace.mkdir()
            with self.assertRaisesRegex(M.Rejected,'NAMESPACE_CHANGED'): M.attest(value)
        self.assertEqual([],list(self.namespace.iterdir()))


if __name__ == '__main__': unittest.main()
