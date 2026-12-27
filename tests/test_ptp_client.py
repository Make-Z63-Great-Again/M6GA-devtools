import ctypes as c
import os
from pathlib import Path
import struct
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid
import zlib
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'host'))
from ptp_client import Client,BackendError,PtpError,request_frame,parse_response


class Transport:
    def __init__(self):self.writes=[];self.lost=False;self.code=0;self.busy=0;self.bad=False
    def read(self,op,params,maximum):
        if op==0x95e0:return struct.pack('<4sIQ4I',b'FXP2',2,0x123456789,1024,3,110,1)+bytes(32)
        assert op==0x95e2 and maximum==1056
        if self.busy:self.busy-=1;raise PtpError(0x2019)
        request=self.writes[-1]
        response=request[:24]+struct.pack('<I',0x80000000|self.code)+bytes(4)+request[32:]
        response=response[:28]+struct.pack('<I',zlib.crc32(response))+response[32:]
        return response[:-1]+bytes([response[-1]^1]) if self.bad else response
    def write(self,op,params,payload):
        assert op==0x95e1 and params==()
        self.writes.append(payload)
        if self.lost:self.lost=False;raise TimeoutError('acknowledgement lost')


class ClientTests(unittest.TestCase):
    def setUp(self):self.t=Transport();self.client=Client(self.t);self.client.hello()
    def test_binary_and_busy(self):
        data=bytes(range(256))*4;self.client.submit(2,data);self.t.busy=2
        self.assertEqual(self.client.fetch(),data);self.assertIsNone(self.client.pending)
    def test_lost_ack_reuses_exact_request(self):
        self.t.lost=True
        with self.assertRaises(TimeoutError):self.client.submit(2,b'x')
        with self.assertRaises(RuntimeError):self.client.submit(2,b'x')
        self.client.retry_submit();self.assertEqual(self.t.writes[0],self.t.writes[1])
        self.assertEqual(self.client.fetch(),b'x')
    def test_backend_error_is_terminal_and_recoverable(self):
        self.client.submit(99);self.t.code=5
        with self.assertRaises(BackendError):self.client.fetch()
        self.assertIsNone(self.client.pending)
        self.t.code=0;self.client.submit(2,b'next');self.assertEqual(self.client.fetch(),b'next')
    def test_corrupt_reply_does_not_lose_pending_job(self):
        self.client.submit(2,b'keep');self.t.bad=True
        with self.assertRaises(ValueError):self.client.fetch()
        self.assertIsNotNone(self.client.pending)
        self.t.bad=False;self.assertEqual(self.client.fetch(),b'keep')
    def test_argument_and_identity_bounds(self):
        for session,id,data in [(0,1,b''),(1,0,b''),(1,1<<32,b''),(1,1,b'a'*1025)]:
            with self.assertRaises(ValueError):request_frame(session,id,2,data)
        self.client.submit(2,b'x');response=self.t.read(0x95e2,(),1056)
        with self.assertRaises(ValueError):parse_response(response,99,1,2)
    def test_v04_region_bounds_and_dynamic_payload_limit(self):
        fxr2 = struct.pack('<4sIII', b'FXR2', 2, 2, 32)
        fxr2 += struct.pack('<4I2Q', 1, 1, 64 * 1024 * 1024, 0, 0x40000000, 1)
        fxr2 += struct.pack('<4I2Q', 2, 1, 128 * 1024 * 1024, 1, 0xa0000000, (1 << 32) | 1)
        with patch.object(self.client, 'query', return_value=fxr2):
            regions = self.client.regions()
        self.assertEqual([r['size'] for r in regions], [64 * 1024 * 1024, 128 * 1024 * 1024])
        too_big = struct.pack('<4sIII', b'FXR2', 2, 1, 32)
        too_big += struct.pack('<4I2Q', 1, 1, 64 * 1024 * 1024 + 1, 0, 0x40000000, 1)
        with patch.object(self.client, 'query', return_value=too_big):
            with self.assertRaises(ValueError):
                self.client.regions()
        self.client.payload_limit = 2048
        with patch.object(self.client, 'query', return_value=b'x' * 2048) as mock_query:
            self.assertEqual(len(self.client.read_region(1, 0, 2048)), 2048)
            mock_query.assert_called_once()
        with self.assertRaises(ValueError):
            self.client.read_region(1, 0, 2049)


class _FakeFunction:
    def __init__(self,function):
        self.function=function
        self.argtypes=None
        self.restype=None
    def __call__(self,*args):return self.function(*args)


class _FakeCfgMgr:
    def __init__(self,text,size_result=0,list_result=0):
        self.text=text;self.size_result=size_result;self.list_result=list_result
        self.guid_bytes=None
        self.CM_Get_Device_Interface_List_SizeW=_FakeFunction(self._size)
        self.CM_Get_Device_Interface_ListW=_FakeFunction(self._list)
    def _size(self,size_ptr,guid_ptr,device,flags):
        if self.size_result:return self.size_result
        c.cast(size_ptr,c.POINTER(c.c_ulong))[0]=len(self.text) + 1
        self.guid_bytes=c.string_at(guid_ptr,16)
        return 0
    def _list(self,guid_ptr,device,buffer,count,flags):
        if self.list_result:return self.list_result
        source=c.create_unicode_buffer(self.text)
        c.memmove(buffer,source,c.sizeof(source))
        return 0


class WpdDiagnosticTests(unittest.TestCase):
    NikonA=r'\\?\usb#vid_04b0&pid_0440#SN-A#{6ac27878-a6fa-4155-ba85-f98f491d4f33}'
    NikonB=r'\\?\usb#vid_04b0&pid_0440#SN-B#{6ac27878-a6fa-4155-ba85-f98f491d4f33}'
    Other=r'\\?\usb#vid_1234&pid_5678#OTHER#{6ac27878-a6fa-4155-ba85-f98f491d4f33}'

    def test_cfmgrid_enumeration_passes_guid_and_parses_nul_list(self):
        from ptp_wpd import WPD_INTERFACE_GUID,enumerate_wpd_interfaces
        text='\0'.join((self.NikonA,self.Other))+'\0\0'
        library=_FakeCfgMgr(text)
        self.assertEqual(enumerate_wpd_interfaces(library),[self.NikonA,self.Other])
        self.assertEqual(library.guid_bytes,uuid.UUID(WPD_INTERFACE_GUID).bytes_le)

    def test_enumeration_errors_are_typed_with_hints(self):
        from ptp_wpd import WpdEnumerationError,enumerate_wpd_interfaces
        library=_FakeCfgMgr('',size_result=0x57)
        with self.assertRaises(WpdEnumerationError) as caught:
            enumerate_wpd_interfaces(library)
        self.assertEqual(caught.exception.kind,'list_size')
        self.assertIn('Windows Portable Devices',str(caught.exception))

    def test_diagnose_selection_and_clear_hints(self):
        from ptp_wpd import diagnose_wpd
        one=diagnose_wpd(paths=[self.NikonA],comtypes_available=True)
        self.assertTrue(one['ready'])
        self.assertEqual(one['selected'],self.NikonA)
        self.assertEqual((one['total_interfaces'],one['nikon_interfaces']),(1,1))
        many=diagnose_wpd(paths=[self.NikonA,self.NikonB],comtypes_available=True)
        self.assertFalse(many['ready'])
        self.assertIsNotNone(many['selection_error'])
        self.assertTrue(any('--serial' in hint for hint in many['hints']))
        chosen=diagnose_wpd(serial='sn-b',paths=[self.NikonA,self.NikonB],
                            comtypes_available=True)
        self.assertEqual(chosen['selected'],self.NikonB)
        wrong=diagnose_wpd(paths=[self.Other],comtypes_available=True)
        self.assertFalse(wrong['ready'])
        self.assertTrue(any('VID_04B0' in hint for hint in wrong['hints']))
        missing=diagnose_wpd(paths=[self.NikonA],comtypes_available=False)
        self.assertTrue(missing['ready'])
        self.assertEqual(missing['backend'],'ctypes-wpd')

    @unittest.skipUnless(sys.platform=='win32','Windows ctypes COM')
    def test_zero_dependency_ctypes_backend_without_comtypes(self):
        from ptp_wpd import WpdPtp
        with patch.dict(sys.modules,{'comtypes':None}),patch.dict(os.environ,{'FENESTRA_WPD_BACKEND':''}):
            w=WpdPtp()
        self.assertEqual(w.backend,'ctypes-wpd')
        values=w.operation(13,0x95e2,(1,2,3,4,1056))
        self.assertEqual(values.GetUnsignedIntegerValue(c.byref(w.key(1001))),0x95e2)
        collection=values.GetIPortableDevicePropVariantCollectionValue(c.byref(w.key(1002)))
        touched=c.c_ulong();collection.GetCount(c.byref(touched))
        self.assertEqual(touched.value,5)

    @unittest.skipUnless(sys.platform=='win32','Windows ctypes vtable')
    def test_raw_device_vtable_open_send_close_indices_offline(self):
        from ptp_wpd import _RawDevice
        calls=[]
        callbacks={}
        slots=(c.c_void_p*12)()
        def install(index,restype,argtypes,fn):
            callback=c.WINFUNCTYPE(restype,c.c_void_p,*argtypes)(fn)
            callbacks[index]=callback
            slots[index]=c.cast(callback,c.c_void_p)
        noop=c.WINFUNCTYPE(c.c_long,c.c_void_p)(lambda _:0)
        for index in range(12):slots[index]=c.cast(noop,c.c_void_p)
        install(2,c.c_ulong,[],lambda ptr:(calls.append('release'),0)[1])
        install(3,c.c_long,[c.c_wchar_p,c.c_void_p],
                lambda ptr,path,client:(calls.append(('open',str(path),client)),0)[1])
        def send(ptr,flags,params,out):
            calls.append(('send',flags,params));out[0]=0x1234;return 0
        install(4,c.c_long,[c.c_uint32,c.c_void_p,c.POINTER(c.c_void_p)],send)
        install(8,c.c_long,[],lambda ptr:(calls.append('close'),0)[1])
        vtable=c.addressof(slots)
        interface=(c.c_void_p*1)(vtable)
        device=_RawDevice(c.addressof(interface))
        device.Open(r'\\?\usb#vid_04b0&pid_0440#test',SimpleNamespace(ptr=0x5678))
        result=device.SendCommand(0,SimpleNamespace(ptr=0x9ABC))
        self.assertEqual(result.ptr,0x1234)
        result.ptr=None
        device.Close()
        self.assertEqual(calls[0],('open',r'\\?\usb#vid_04b0&pid_0440#test',0x5678))
        self.assertIn(('send',0,0x9ABC),calls)
        self.assertIn('close',calls)
        self.assertIn('release',calls)


@unittest.skipUnless(sys.platform=='win32','Windows COM contract')
class WpdLocalTests(unittest.TestCase):
    def setUp(self):
        from ptp_wpd import WpdPtp
        self.w=WpdPtp()
    def test_typed_parameters_without_opening_camera(self):
        values=self.w.operation(13,0x95e2,(1,2,3,4,1056))
        self.assertEqual(values.GetUnsignedIntegerValue(c.byref(self.w.key(1001))),0x95e2)
        collection=values.GetIPortableDevicePropVariantCollectionValue(c.byref(self.w.key(1002)))
        count=c.c_ulong();collection.GetCount(c.byref(count));self.assertEqual(count.value,5)
        self.assertIsNone(self.w.device)
    def test_buffer_roundtrip_and_free(self):
        data=bytes(range(256));v=self.w.values();raw=(c.c_ubyte*len(data)).from_buffer_copy(data)
        v.SetBufferValue(c.byref(self.w.key(1012)),raw,len(data))
        pointer,count=v.GetBufferValue(c.byref(self.w.key(1012)))
        try:self.assertEqual(c.string_at(pointer,count),data)
        finally:self.w.free(pointer)
    def test_non_fenestra_operation_rejected_before_transport(self):
        with self.assertRaises(ValueError):self.w.operation(13,0x9440,())
        with self.assertRaises(ValueError):self.w.operation(13,0x95e2,(1,)*6)


class Op6Op7ClientImportTests(unittest.TestCase):
    def test_op6_op7_modules_import_without_opening_device(self):
        import debug_terminal
        import linux_debug
        import ptp_rtos
        self.assertTrue(hasattr(ptp_rtos, 'RtosDebug'))
        self.assertTrue(hasattr(linux_debug, 'LinuxDebug'))
        self.assertTrue(hasattr(debug_terminal, 'DebugTerminal'))


if __name__=='__main__':unittest.main()
