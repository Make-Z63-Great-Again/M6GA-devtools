import struct
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'host'))
import fenestra_devtools as cli
from ptp_usbip import UsbIpPtp


class UsbIpStartupTest(unittest.TestCase):
    def setUp(self):
        self.cam = UsbIpPtp('fixture', wait_for_boot=True)
        self.cam.ep_in, self.cam.ep_out = 1, 2
        self.cam.sock = Mock()
        self.cam.boot_deadline = time.monotonic() + 180
        self.cam.sock.gettimeout.return_value = 5.0
        self.cam.sock.recv.side_effect = lambda _: struct.pack('>II40x', 3, self.cam.seq)

    @patch('ptp_usbip.time.sleep')
    @patch('ptp_usbip.time.monotonic', return_value=10.0)
    def test_wait_before_import_without_ptp_replay(self, clock, sleep):
        dev = bytearray(312)
        dev[256:259] = b'1-1'
        dev[311] = 1
        self.cam.sock.recv.side_effect = [
            struct.pack('>HHII', 0x111, 5, 0, 0),
            struct.pack('>HHII', 0x111, 5, 0, 1), dev, bytes(4),
            struct.pack('>HHI', 0x111, 3, 0), dev]
        self.cam._import_device()
        ops = [struct.unpack_from('>H', call.args[0], 2)[0]
               for call in self.cam.sock.sendall.call_args_list]
        self.assertEqual(ops, [0x8005, 0x8005, 0x8003])
        self.assertEqual(self.cam.boot_deadline, 190.0)
        sleep.assert_called_once()

    def test_device_list_error_never_imports(self):
        self.cam.sock.recv.side_effect = [struct.pack('>HHII', 0x111, 5, 1, 0)]
        with self.assertRaises(OSError):
            self.cam._import_device()
        self.cam.sock.sendall.assert_called_once()

    @patch('ptp_usbip.time.sleep')
    @patch('ptp_usbip.time.monotonic', return_value=0.0)
    def test_missing_device_never_imports_after_timeout(self, clock, sleep):
        self.cam.sock.recv.side_effect = [struct.pack('>HHII', 0x111, 5, 0, 0)]
        sleep.side_effect = lambda _: setattr(clock, 'return_value', 180.0)
        with self.assertRaises(TimeoutError):
            self.cam._import_device()
        self.cam.sock.sendall.assert_called_once()

    @patch('ptp_usbip.time.monotonic', return_value=179.0)
    def test_no_command_after_late_configuration(self, clock):
        self.cam.boot_deadline = 180.0
        self.cam._control(0, 9, 1, 0, b'')
        self.assertEqual(self.cam.sock.settimeout.call_args_list[0].args, (1.0,))
        clock.return_value = 180.0
        with self.assertRaises(TimeoutError):
            self.cam._transaction(0x1001, maximum=64)
        self.cam.sock.sendall.assert_called_once()
        self.assertTrue(self.cam.tainted)

    @patch('ptp_usbip.time.monotonic')
    def test_empty_urbs_do_not_restart_the_timeout(self, clock):
        clock.return_value = 0

        def empty(*args, **kwargs):
            clock.return_value += 1
            self.assertLessEqual(clock.return_value, 5)
            return 0, b''

        self.cam._submit = Mock(side_effect=empty)
        with self.assertRaises(TimeoutError):
            self.cam._bulk_in(1, 512)

    @patch('ptp_usbip.time.monotonic', side_effect=[0, 1, 5])
    def test_fragmented_header_has_one_deadline(self, clock):
        self.cam.sock.recv.side_effect = [b'a', b'b']
        with self.assertRaises(TimeoutError):
            self.cam._recvn(self.cam.sock, 2)
        self.cam.sock.recv.assert_called_once_with(2)
        self.cam.sock.settimeout.assert_called_with(5.0)

    def test_response_has_at_most_five_parameters(self):
        self.cam._bulk_in = Mock(side_effect=[struct.pack('<IHHI', 36, 3, 0x2001, 1)])
        with self.assertRaises(ValueError):
            self.cam._transaction(0x1002, (1,))
        self.assertTrue(self.cam.tainted)
        self.cam._bulk_in.assert_called_once()

    def test_wrong_usbip_sequence_fails_before_reading_body(self):
        self.cam.sock.recv.side_effect = [struct.pack('>II16xI20x', 3, 2, 8)]
        with self.assertRaises(OSError):
            self.cam._transaction(0x1002, (1,))
        self.cam.sock.recv.assert_called_once_with(48)
        self.assertTrue(self.cam.tainted)

    def test_split_and_coalesced_ptp_packets(self):
        packet = (struct.pack('<IHHI', 15, 2, 0x1004, 1) + b'abc' +
                  struct.pack('<IHHI', 12, 3, 0x2001, 1))
        self.cam._bulk_in = Mock(side_effect=[packet[:5], packet[5:]])
        self.assertEqual(self.cam.standard(0x1004), b'abc')

    @patch('ptp_usbip.time.monotonic', return_value=30.0)
    def test_first_command_only(self, clock):
        self.cam.boot_deadline = 190.0
        for tid in (1, 2):
            self.cam._bulk_in = Mock(return_value=(
                struct.pack('<IHHIB', 13, 2, 0x1001, tid, 7) +
                struct.pack('<IHHI', 12, 3, 0x2001, tid)))
            self.assertEqual(self.cam._transaction(0x1001, maximum=1), b'\x07')
        waits = [c.args[0] for c in self.cam.sock.settimeout.call_args_list]
        self.assertEqual(waits, [160, 5, 5, 5])
        self.assertEqual(self.cam.sock.sendall.call_count, 2)

    def test_no_replay_or_close_session_after_timeout(self):
        sock = self.cam.sock
        sock.recv.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.cam._transaction(0x1001, maximum=64)
        with self.assertRaises(RuntimeError):
            self.cam._transaction(0x1001, maximum=64)
        self.cam.close()
        sock.sendall.assert_called_once()
        sock.close.assert_called_once()

    @patch('ptp_usbip.UsbIpPtp', side_effect=TimeoutError)
    def test_cli_preserves_explicit_timeout(self, transport):
        for flags, ms, boot in (([], 10000, True), (['--timeout', '3'], 3000, False)):
            args = cli.build_parser().parse_args(['--usbip', 'fixture', *flags, 'read-all', '--output', 'unused'])
            with self.assertRaises(TimeoutError), cli.open_session(args):
                self.fail('unexpected connection')
            transport.assert_called_with('fixture', timeout_ms=ms, wait_for_boot=boot)

    @patch('fenestra_devtools.Client')
    @patch('ptp_transport.open_transport')
    def test_standard_reads_skip_hello_and_respect_native_timeout(self, transport, client):
        for flags, ms in (([], None), (['--timeout', '12.5'], 12500)):
            args = cli.build_parser().parse_args([
                *flags, 'read-all', '--no-fenestra', '--output', 'unused'])
            with cli.open_session(args, require_bridge=False) as (cam, _, bridge, _):
                self.assertIs(cam, transport.return_value.__enter__.return_value)
                self.assertIsNone(bridge)
            self.assertEqual(transport.call_args.kwargs['timeout_ms'], ms)
        client.assert_not_called()

    @patch('fenestra_devtools.Client')
    @patch('ptp_usbip.UsbIpPtp')
    def test_bridge_commands_still_require_hello(self, transport, client):
        client.return_value.hello.side_effect = TimeoutError
        args = cli.build_parser().parse_args(['--usbip', 'fixture', 'doctor'])
        with self.assertRaises(TimeoutError), cli.open_session(args):
            self.fail('unexpected bridge session')
        client.return_value.hello.assert_called_once_with()
        transport.return_value.__exit__.assert_called_once()
