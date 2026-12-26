"""Windows native WPD MTP extensions; constructing this object does not open USB.

Constants/transfer lifecycle: Microsoft WpdMtpExtensions.h and PortableDevice.h,
https://learn.microsoft.com/windows/win32/wpd_sdk/supporting-mtp-extensions
The COM contract is locally tested; actual camera transfers require qualification.
"""
import ctypes as c
import importlib.util
import os
import sys
from pathlib import Path
import uuid
from ptp_contract import MAX_FRAME,NoUsbDevice,check_profile,identify,nikon_interface,validate_transfer
from fenestra_card_ptp import MAX_STANDARD_OBJECT, STANDARD_READ_OPS

ROOT=Path(__file__).resolve().parents[1]
COMMON='{F0422A9C-5DC8-4440-B5BD-5DF28835658A}'
MTP='{4D545058-1A2E-4106-A357-771E0819FC56}'
WPD_INTERFACE_GUID='{6AC27878-A6FA-4155-BA85-F98F491D4F33}'
CR_SUCCESS=0
CR_BUFFER_SMALL=0x1A
WPD_HINT='Check the USB cable/port, power the camera on, close apps that may own the camera, and confirm it appears under Windows Portable Devices.'
COMTYPES_HINT='Install Windows host dependencies: python -m pip install -r requirements-host.txt (comtypes==1.4.13).'


class WpdEnumerationError(RuntimeError):
    def __init__(self,kind,message,hint=WPD_HINT):
        self.kind=kind
        self.hint=hint
        super().__init__(f'{message}. {hint}')


class _Guid(c.Structure):
    _fields_=[('Data1',c.c_uint32),('Data2',c.c_uint16),('Data3',c.c_uint16),('Data4',c.c_ubyte*8)]


class _PropertyKey(c.Structure):
    _fields_=[('fmtid',_Guid),('pid',c.c_uint32)]


class _RawPropVariant(c.Structure):
    _fields_=[('data',c.c_ubyte*(8+2*c.sizeof(c.c_void_p)))]


CLSID_PORTABLE_DEVICE_FTM='f7c0039a-4762-488a-b4b3-760ef9a1ba9b'
CLSID_PORTABLE_DEVICE_VALUES='0c15d503-d017-47ce-9016-7b3f978721cc'
CLSID_PORTABLE_DEVICE_KEY_COLLECTION='de2d022d-2480-43be-97f0-d1fa2cf98f4f'
CLSID_PORTABLE_DEVICE_PROP_VARIANT_COLLECTION='08a99e2f-6d6d-4b80-af5a-baf2bcbe4cb9'
IID_IPORTABLE_DEVICE='625e2df8-6392-4cf0-9ad1-3cfa5f17775c'
IID_IPORTABLE_DEVICE_VALUES='6848f6f2-3155-4f86-b6f5-263eeeab3143'
IID_IPORTABLE_DEVICE_KEY_COLLECTION='dada2357-e0ad-492e-98db-dd61c53ba353'
IID_IPORTABLE_DEVICE_PROP_VARIANT_COLLECTION='89b2e422-4f1b-4316-bcef-a44afea83eb3'
COINIT_MULTITHREADED=0
CLSCTX_INPROC_SERVER=1
RPC_E_CHANGED_MODE=0x80010106


def _guid(value):
    return _Guid.from_buffer_copy(uuid.UUID(value).bytes_le)


def _raw_call(pointer,index,restype,argtypes,*args):
    if not pointer:raise OSError('null COM interface')
    vtable=c.cast(pointer,c.POINTER(c.c_void_p))[0]
    entry=c.cast(vtable,c.POINTER(c.c_void_p))[index]
    function=c.WINFUNCTYPE(restype,c.c_void_p,*argtypes)(entry)
    return function(pointer,*args)


def _raw_check(hr):
    if hr<0:raise OSError(f'WPD HRESULT 0x{hr&0xffffffff:08x}')
    return hr


def _raw_free(pointer):
    if pointer:
        free=c.WinDLL('ole32').CoTaskMemFree
        free.argtypes=[c.c_void_p];free.restype=None
        free(pointer)


class _RawBase:
    def __init__(self,pointer):self.ptr=pointer
    def _call(self,index,argtypes,*args):
        return _raw_check(_raw_call(self.ptr,index,c.c_long,argtypes,*args))
    def close(self):
        pointer,self.ptr=self.ptr,None
        if pointer:
            try:_raw_call(pointer,2,c.c_ulong,[])
            except Exception:pass
    def __del__(self):
        try:self.close()
        except Exception:pass


class _RawValues(_RawBase):
    def SetStringValue(self,key,value):
        self._call(7,[c.c_void_p,c.c_wchar_p],key,value)
    def GetStringValue(self,key):
        value=c.c_void_p()
        self._call(8,[c.c_void_p,c.POINTER(c.c_void_p)],key,c.byref(value))
        try:return c.wstring_at(value.value) if value.value else ''
        finally:_raw_free(value.value)
    def SetUnsignedIntegerValue(self,key,value):
        self._call(9,[c.c_void_p,c.c_uint32],key,value)
    def GetUnsignedIntegerValue(self,key):
        value=c.c_uint32()
        self._call(10,[c.c_void_p,c.POINTER(c.c_uint32)],key,c.byref(value))
        return value.value
    def SetUnsignedLargeIntegerValue(self,key,value):
        self._call(13,[c.c_void_p,c.c_uint64],key,value)
    def GetUnsignedLargeIntegerValue(self,key):
        value=c.c_uint64()
        self._call(14,[c.c_void_p,c.POINTER(c.c_uint64)],key,c.byref(value))
        return value.value
    def GetErrorValue(self,key):
        value=c.c_int32()
        self._call(20,[c.c_void_p,c.POINTER(c.c_int32)],key,c.byref(value))
        return value.value
    def SetGuidValue(self,key,value):
        self._call(27,[c.c_void_p,c.c_void_p],key,value)
    def SetBufferValue(self,key,value,size):
        self._call(29,[c.c_void_p,c.c_void_p,c.c_uint32],key,
                   c.cast(value,c.c_void_p),size)
    def GetBufferValue(self,key):
        value=c.c_void_p();size=c.c_uint32()
        self._call(30,[c.c_void_p,c.POINTER(c.c_void_p),c.POINTER(c.c_uint32)],
                   key,c.byref(value),c.byref(size))
        return value.value,size.value
    def SetIPortableDevicePropVariantCollectionValue(self,key,collection):
        self._call(33,[c.c_void_p,c.c_void_p],key,collection.ptr)
    def GetIPortableDevicePropVariantCollectionValue(self,key):
        value=c.c_void_p()
        self._call(34,[c.c_void_p,c.POINTER(c.c_void_p)],key,c.byref(value))
        if not value.value:raise OSError('WPD returned a null propvariant collection')
        return _RawCollection(value.value)
    def GetValue(self,key):
        value=_RawPropVariant()
        self._call(6,[c.c_void_p,c.POINTER(_RawPropVariant)],key,c.byref(value))
        return value


class _RawCollection(_RawBase):
    def GetCount(self,output=None):
        count=c.c_uint32()
        self._call(3,[c.POINTER(c.c_uint32)],c.byref(count))
        if output is not None:output._obj.value=count.value
        return count.value
    def Add(self,variant):
        target=variant._obj if hasattr(variant,'_obj') else variant
        self._call(5,[c.POINTER(_RawPropVariant)],target)


class _RawKeyCollection(_RawBase):
    def Add(self,key):
        self._call(5,[c.c_void_p],key)


class _RawProperties(_RawBase):
    def GetValues(self,object_id,keys):
        value=c.c_void_p()
        self._call(5,[c.c_wchar_p,c.c_void_p,c.POINTER(c.c_void_p)],
                   object_id,keys.ptr,c.byref(value))
        if not value.value:raise OSError('WPD returned null values')
        return _RawValues(value.value)


class _RawContent(_RawBase):
    def Properties(self):
        value=c.c_void_p()
        self._call(4,[c.POINTER(c.c_void_p)],c.byref(value))
        if not value.value:raise OSError('WPD returned null properties')
        return _RawProperties(value.value)


class _RawDevice(_RawBase):
    def Open(self,path,client_info):
        self._call(3,[c.c_wchar_p,c.c_void_p],path,client_info.ptr)
    def SendCommand(self,flags,parameters):
        value=c.c_void_p()
        self._call(4,[c.c_uint32,c.c_void_p,c.POINTER(c.c_void_p)],
                   0,parameters.ptr,c.byref(value))
        if not value.value:raise OSError('WPD returned null command results')
        return _RawValues(value.value)
    def Content(self):
        value=c.c_void_p()
        self._call(5,[c.POINTER(c.c_void_p)],c.byref(value))
        if not value.value:raise OSError('WPD returned null content')
        return _RawContent(value.value)
    def Close(self):
        if self.ptr:self._call(8,[])
        self.close()


class _RawApi:
    _tagpropertykey=_PropertyKey
    PortableDeviceFTM='PortableDeviceFTM'
    IPortableDevice='IPortableDevice'
    IPortableDeviceValues='IPortableDeviceValues'
    IPortableDeviceKeyCollection='IPortableDeviceKeyCollection'
    IPortableDevicePropVariantCollection='IPortableDevicePropVariantCollection'


class _RawTypes:
    PortableDeviceValues='PortableDeviceValues'
    PortableDeviceKeyCollection='PortableDeviceKeyCollection'
    PortableDevicePropVariantCollection='PortableDevicePropVariantCollection'


class _RawCom:
    COMError=OSError
    @staticmethod
    def GUID(value):return _guid(value)


class _RawClient:
    _FACTORY={
        'IPortableDevice':(CLSID_PORTABLE_DEVICE_FTM,IID_IPORTABLE_DEVICE,_RawDevice),
        'IPortableDeviceValues':(CLSID_PORTABLE_DEVICE_VALUES,IID_IPORTABLE_DEVICE_VALUES,_RawValues),
        'IPortableDeviceKeyCollection':(CLSID_PORTABLE_DEVICE_KEY_COLLECTION,IID_IPORTABLE_DEVICE_KEY_COLLECTION,_RawKeyCollection),
        'IPortableDevicePropVariantCollection':(CLSID_PORTABLE_DEVICE_PROP_VARIANT_COLLECTION,IID_IPORTABLE_DEVICE_PROP_VARIANT_COLLECTION,_RawCollection),
    }
    def __init__(self):
        if sys.platform!='win32':raise RuntimeError('ctypes WPD fallback requires Windows')
        self.ole=c.WinDLL('ole32')
        self.ole.CoInitializeEx.argtypes=[c.c_void_p,c.c_ulong]
        self.ole.CoInitializeEx.restype=c.c_long
        hr=self.ole.CoInitializeEx(None,COINIT_MULTITHREADED)
        if hr<0 and (hr&0xffffffff)!=RPC_E_CHANGED_MODE:
            raise OSError(f'CoInitializeEx failed: 0x{hr&0xffffffff:08x}')
        self.ole.CoCreateInstance.argtypes=[
            c.POINTER(_Guid),c.c_void_p,c.c_uint32,c.POINTER(_Guid),c.POINTER(c.c_void_p)]
        self.ole.CoCreateInstance.restype=c.c_long
        self.ole.CoTaskMemFree.argtypes=[c.c_void_p];self.ole.CoTaskMemFree.restype=None
        self.free=self.ole.CoTaskMemFree
    def CreateObject(self,_class=None,*,interface=None):
        try:clsid_s,iid_s,kind=self._FACTORY[interface]
        except KeyError as error:raise ValueError(f'unsupported WPD factory interface {interface!r}') from error
        clsid=_guid(clsid_s);iid=_guid(iid_s);pointer=c.c_void_p()
        hr=self.ole.CoCreateInstance(c.byref(clsid),None,CLSCTX_INPROC_SERVER,
                                     c.byref(iid),c.byref(pointer))
        _raw_check(hr)
        if not pointer.value:raise OSError('WPD factory returned a null interface')
        return kind(pointer.value)


def enumerate_wpd_interfaces(library=None):
    """Enumerate present WPD interface paths without opening a device or COM object."""
    if library is None:
        if sys.platform!='win32':
            raise WpdEnumerationError('unsupported_platform',
                'Windows WPD enumeration is only available on Windows',
                'Run this diagnostic on Windows, or use PyUSB on Linux/macOS.')
        try:library=c.WinDLL('CfgMgr32.dll')
        except OSError as error:
            raise WpdEnumerationError('cfg_loader',f'cannot load CfgMgr32.dll: {error}') from error
    try:
        size_fn=library.CM_Get_Device_Interface_List_SizeW
        list_fn=library.CM_Get_Device_Interface_ListW
        size_fn.argtypes=[c.POINTER(c.c_ulong),c.POINTER(_Guid),c.c_wchar_p,c.c_ulong]
        size_fn.restype=c.c_ulong
        list_fn.argtypes=[c.POINTER(_Guid),c.c_wchar_p,c.c_wchar_p,c.c_ulong,c.c_ulong]
        list_fn.restype=c.c_ulong
        guid=_Guid.from_buffer_copy(uuid.UUID(WPD_INTERFACE_GUID).bytes_le)
        for _ in range(3):
            size=c.c_ulong()
            rc=size_fn(c.byref(size),c.byref(guid),None,0)
            if rc==CR_BUFFER_SMALL:continue
            if rc!=CR_SUCCESS:
                raise WpdEnumerationError('list_size',
                    f'CM_Get_Device_Interface_List_SizeW failed with CONFIGRET 0x{rc:08x}')
            if not size.value:return []
            buffer=c.create_unicode_buffer(size.value)
            rc=list_fn(c.byref(guid),None,buffer,size.value,0)
            if rc==CR_BUFFER_SMALL:continue
            if rc!=CR_SUCCESS:
                raise WpdEnumerationError('list_read',
                    f'CM_Get_Device_Interface_ListW failed with CONFIGRET 0x{rc:08x}')
            return [part for part in buffer[:].split('\0') if part]
    except WpdEnumerationError:raise
    except Exception as error:
        raise WpdEnumerationError('api',f'WPD device-interface enumeration failed: {error}') from error
    raise WpdEnumerationError('buffer_size','WPD interface list kept changing while it was enumerated')


def classify_wpd_interfaces(paths):
    paths=list(paths)
    interfaces=[{'path':path,'nikon':nikon_interface(path)} for path in paths]
    hints=[]
    if not interfaces:
        hints.append('No Windows WPD interfaces were found. '+WPD_HINT)
    elif not any(item['nikon'] for item in interfaces):
        hints.append('Windows WPD interfaces exist, but none has Nikon VID_04B0. Reconnect the camera or check its USB/PTP mode.')
    return {
        'interfaces':interfaces,
        'total_interfaces':len(interfaces),
        'nikon_interfaces':sum(1 for item in interfaces if item['nikon']),
        'hints':hints,
    }


def diagnose_wpd(*,serial=None,device_index=None,paths=None,comtypes_available=None):
    """Return a JSON-safe Windows WPD/PTP enumeration report without opening USB."""
    if serial is not None and device_index is not None:
        raise ValueError('specify at most one of serial or device_index')
    if device_index is not None and (type(device_index) is not int or device_index<0):
        raise ValueError('device_index must be a non-negative integer')
    comtypes_installed=bool(importlib.util.find_spec('comtypes')) if comtypes_available is None else bool(comtypes_available)
    requested=os.environ.get('FENESTRA_WPD_BACKEND','').strip().lower()
    backend=('comtypes' if requested=='comtypes' or (requested not in ('ctypes','raw') and comtypes_installed)
             else 'ctypes-wpd')
    report={
        'platform':sys.platform,'bus':'WPD','supported':sys.platform=='win32',
        'wpd_interface_guid':WPD_INTERFACE_GUID,
        'comtypes_available':comtypes_installed,
        'backend':backend,
        'interfaces':[],'total_interfaces':0,'nikon_interfaces':0,
        'selected':None,'selection_error':None,'hints':[],'ready':False,
    }
    if paths is None:
        try:paths=enumerate_wpd_interfaces()
        except WpdEnumerationError as error:
            report.update(error=str(error),error_kind=error.kind,hints=[error.hint])
            return report
    classified=classify_wpd_interfaces(paths)
    report.update(classified)
    matches=[item['path'] for item in report['interfaces'] if item['nikon']]
    if matches:
        try:report['selected']=WpdPtp.select_match(matches,serial=serial,device_index=device_index)
        except RuntimeError as error:
            report['selection_error']=str(error)
            report['hints'].append(str(error)+'. Pass --serial <part-of-serial> or --device-index <N>.')
    report['ready']=bool(report['selected'])
    return report


class WpdPtp:
    def __init__(self,profile='auto',*,serial=None,device_index=None):
        if serial is not None and device_index is not None:
            raise ValueError('specify at most one of serial or device_index')
        if device_index is not None and (type(device_index) is not int or device_index<0):
            raise ValueError('device_index must be a non-negative integer')
        self.expected_profile=check_profile(profile)
        self.serial=serial;self.device_index=device_index
        requested=os.environ.get('FENESTRA_WPD_BACKEND','').strip().lower()
        use_ctypes=requested in ('ctypes','raw')
        comtypes=None
        if not use_ctypes:
            try:
                import comtypes
                import comtypes.client
                import comtypes.gen
            except (ModuleNotFoundError, OSError) as error:
                if requested=='comtypes':
                    raise RuntimeError('Windows WPD/PTP transport requires comtypes. '+COMTYPES_HINT) from error
                use_ctypes=True
        if use_ctypes:
            self.device=None;self.backend='ctypes-wpd'
            self.com=_RawCom();self.client=_RawClient()
            self.api=_RawApi;self.types=_RawTypes;self.free=self.client.free
        else:
            self.device=None;self.backend='comtypes'
            self.com=comtypes;self.client=comtypes.client
            generated=ROOT/'build/comtypes_gen';generated.mkdir(parents=True,exist_ok=True)
            self.client.gen_dir=str(generated);comtypes.gen.__path__=[str(generated)]
            self.client.GetModule(str(Path(os.environ['SystemRoot'])/'System32/PortableDeviceApi.dll'))
            self.client.GetModule(str(Path(os.environ['SystemRoot'])/'System32/PortableDeviceTypes.dll'))
            from comtypes.gen import PortableDeviceApiLib as api, PortableDeviceTypesLib as types
            self.api=api;self.types=types
            self.free=c.OleDLL('ole32').CoTaskMemFree
            self.free.argtypes=[c.c_void_p];self.free.restype=None

    def key(self,pid,category=MTP):
        k=self.api._tagpropertykey();k.fmtid=self.com.GUID(category);k.pid=pid;return k

    def values(self):
        return self.client.CreateObject(self.types.PortableDeviceValues,interface=self.api.IPortableDeviceValues)

    def command(self,id):
        v=self.values();category=self.com.GUID(MTP)
        v.SetGuidValue(c.byref(self.key(1001,COMMON)),c.byref(category))
        v.SetUnsignedIntegerValue(c.byref(self.key(1002,COMMON)),id)
        return v

    def _mtp_request(self,id,opcode,params):
        if len(params)>5 or any(type(n) is not int or not 0<=n<1<<32 for n in params):
            raise ValueError('bounded MTP parameters required')
        v=self.command(id)
        v.SetUnsignedIntegerValue(c.byref(self.key(1001)),opcode)
        collection=self.client.CreateObject(self.types.PortableDevicePropVariantCollection,
            interface=self.api.IPortableDevicePropVariantCollection)
        temporary=self.values()
        for n in params:
            temporary.SetUnsignedIntegerValue(c.byref(self.key(1001)),n)
            variant=temporary.GetValue(c.byref(self.key(1001)))
            collection.Add(c.byref(variant))
        v.SetIPortableDevicePropVariantCollectionValue(c.byref(self.key(1002)),collection)
        return v

    def operation(self,id,opcode,params):
        if opcode not in (0x95e0,0x95e1,0x95e2,0x95e3):
            raise ValueError('only bounded Fenestra PTP operations permitted')
        return self._mtp_request(id, opcode, params)

    @staticmethod
    def select_match(matches,*,serial=None,device_index=None):
        if not matches:raise RuntimeError('no Nikon WPD device found')
        if serial is not None:
            needle=str(serial).strip().lower()
            found=[m for m in matches if needle in m.lower()]
            if len(found)!=1:
                raise RuntimeError(f'expected one Nikon WPD device matching serial {serial!r} (found {len(found)} of {len(matches)})')
            return found[0]
        if device_index is not None:
            if not 0<=device_index<len(matches):
                raise RuntimeError(f'Nikon WPD device index {device_index} out of range (found {len(matches)})')
            return matches[device_index]
        if len(matches)!=1:
            raise RuntimeError(f'expected one Nikon WPD device (found {len(matches)}; pass --serial or --device-index)')
        return matches[0]

    def __enter__(self):
        paths=enumerate_wpd_interfaces()
        report=diagnose_wpd(serial=self.serial,device_index=self.device_index,paths=paths)
        if not report['nikon_interfaces']:
            raise NoUsbDevice('no Nikon WPD device found')
        if report['selected'] is None:
            detail=report['selection_error'] or '; '.join(report['hints']) or 'no matching interface'
            raise RuntimeError('Nikon WPD/PTP device unavailable: '+detail)
        chosen=report['selected']
        d=self.client.CreateObject(self.api.PortableDeviceFTM,interface=self.api.IPortableDevice)
        d.Open(chosen,self.values());self.device=d
        try:
            keys=self.client.CreateObject(self.types.PortableDeviceKeyCollection,interface=self.api.IPortableDeviceKeyCollection)
            model=self.key(8,'{26D4979A-E643-4626-9E2B-736DC0C92FDC}')
            version=self.key(3,'{26D4979A-E643-4626-9E2B-736DC0C92FDC}')
            keys.Add(c.byref(model));keys.Add(c.byref(version))
            values=d.Content().Properties().GetValues('DEVICE',keys)
            self.identity=dict(model=values.GetStringValue(c.byref(model)),version=values.GetStringValue(c.byref(version)))
            self.profile=identify(self.identity['model'],self.identity['version'],self.expected_profile)
        except BaseException:
            self.close();raise
        return self

    def close(self):
        if self.device is not None:
            d=self.device;self.device=None;d.Close()

    def __exit__(self,*args):self.close()

    def send(self,values):
        if self.device is None:raise RuntimeError('WPD not open')
        result=self.device.SendCommand(0,values)
        hr=result.GetErrorValue(c.byref(self.key(1003,COMMON)))
        if hr<0:raise OSError(f'WPD HRESULT 0x{hr&0xffffffff:08x}')
        return result

    def check_response(self,result,required=False):
        from ptp_client import PtpError
        try:code=result.GetUnsignedIntegerValue(c.byref(self.key(1003)))
        except self.com.COMError:
            if required:raise
            return
        if code!=0x2001:raise PtpError(code)

    def context_command(self,id,context):
        v=self.command(id);v.SetStringValue(c.byref(self.key(1006)),context);return v

    def transfer(self,opcode,params,payload,maximum):
        params=validate_transfer(opcode,params,payload,maximum)
        writing=payload is not None
        if writing and (opcode!=0x95e1 or not 32<=len(payload)<=MAX_FRAME):raise ValueError('invalid Fenestra submit')
        if not writing and (opcode not in (0x95e0,0x95e2,0x95e3) or not 1<=maximum<=MAX_FRAME):raise ValueError('invalid Fenestra read')
        start=self.operation(14 if writing else 13,opcode,params)
        if writing:start.SetUnsignedLargeIntegerValue(c.byref(self.key(1007)),len(payload))
        result=self.send(start)
        try:context=result.GetStringValue(c.byref(self.key(1006)))
        except self.com.COMError:
            self.check_response(result)
            raise
        output=bytearray();failed=False
        try:
            self.check_response(result)
            total=len(payload) if writing else result.GetUnsignedLargeIntegerValue(c.byref(self.key(1007)))
            if total>(MAX_FRAME if writing else maximum):raise ValueError('unexpected transfer size')
            offset=0
            while offset<total:
                n=min(65536,total-offset)
                v=self.context_command(16 if writing else 15,context)
                v.SetUnsignedIntegerValue(c.byref(self.key(1010 if writing else 1008)),n)
                raw=(c.c_ubyte*n).from_buffer_copy(payload[offset:offset+n] if writing else bytes(n))
                v.SetBufferValue(c.byref(self.key(1012)),raw,n)
                part=self.send(v)
                transferred=part.GetUnsignedIntegerValue(c.byref(self.key(1011 if writing else 1009)))
                if not 0<transferred<=n:raise ValueError('invalid WPD transfer progress')
                if not writing:
                    pointer,count=part.GetBufferValue(c.byref(self.key(1012)))
                    try:
                        if count!=transferred:raise ValueError('WPD buffer count differs')
                        output.extend(c.string_at(pointer,count))
                    finally:self.free(pointer)
                offset+=transferred
        except BaseException:
            failed=True;raise
        finally:
            try:self.check_response(self.send(self.context_command(17,context)),required=True)
            except Exception:
                if not failed:raise
        return bytes(output)

    def read(self,opcode,params,maximum):return self.transfer(opcode,params,None,maximum)
    def write(self,opcode,params,payload):self.transfer(opcode,params,payload,0)

    def standard(self,opcode,params=(),payload=None,maximum=4096):
        if opcode not in STANDARD_READ_OPS or payload is not None:
            raise ValueError('only bounded standard PTP read operations permitted')
        if type(maximum) is not int or not 1<=maximum<=MAX_STANDARD_OBJECT:
            raise ValueError('standard PTP read maximum differs')
        if self.device is None:raise RuntimeError('WPD not open')
        if len(params)>5 or any(type(n) is not int or not 0<=n<1<<32 for n in params):
            raise ValueError('bounded MTP parameters required')
        start=self._mtp_request(13,opcode,tuple(params))
        result=self.send(start)
        context=result.GetStringValue(c.byref(self.key(1006)))
        output=bytearray();failed=False
        try:
            self.check_response(result)
            total=result.GetUnsignedLargeIntegerValue(c.byref(self.key(1007)))
            if total>maximum:raise ValueError('unexpected standard PTP transfer size')
            offset=0
            while offset<total:
                n=min(65536,total-offset)
                v=self.context_command(15,context)
                v.SetUnsignedIntegerValue(c.byref(self.key(1008)),n)
                raw=(c.c_ubyte*n)()
                v.SetBufferValue(c.byref(self.key(1012)),raw,n)
                part=self.send(v)
                transferred=part.GetUnsignedIntegerValue(c.byref(self.key(1009)))
                if not 0<transferred<=n:raise ValueError('invalid WPD transfer progress')
                pointer,count=part.GetBufferValue(c.byref(self.key(1012)))
                try:
                    if count!=transferred:raise ValueError('WPD buffer count differs')
                    output.extend(c.string_at(pointer,count))
                finally:self.free(pointer)
                offset+=transferred
        except BaseException:
            failed=True;raise
        finally:
            try:self.check_response(self.send(self.context_command(17,context)),required=True)
            except Exception:
                if not failed:raise
        return bytes(output)
