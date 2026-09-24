// Direct Omi Glass connection over Web Bluetooth (Chrome / Android Chrome only).
// Ported from omiGlass (MIT): omi/omiGlass/sources/modules/useDevice.ts,
// sources/app/DeviceView.tsx (usePhotos), sources/modules/imaging.ts, sources/utils/base64.ts.
// Changes: photos are taken on demand (not every 5 s), no rotation for orientation 0,
// no LLM agent — the Basira Pi does the AI.
import * as React from 'react';

const OMI_SERVICE = '19b10000-e8f2-537e-4f6c-d104768a1214';
const PHOTO_DATA = '19b10005-e8f2-537e-4f6c-d104768a1214';
const PHOTO_CONTROL = '19b10006-e8f2-537e-4f6c-d104768a1214';

export type GlassPhoto = { data: Uint8Array; timestamp: number };

export function useOmiGlass() {
    const [device, setDevice] = React.useState<BluetoothRemoteGATTServer | null>(null);
    const [error, setError] = React.useState<string | null>(null);

    const connect = React.useCallback(async () => {
        setError(null);
        try {
            const bt = await navigator.bluetooth.requestDevice({
                filters: [{ name: 'OMI Glass' }],
                optionalServices: [OMI_SERVICE, 'device_information'],
            });
            // Assign (not addEventListener) so reconnecting to the same device keeps one handler
            bt.ongattserverdisconnected = async () => {
                try {
                    setDevice(await bt.gatt!.connect());           // auto-reconnect
                } catch {
                    setDevice(null);
                }
            };
            setDevice(await bt.gatt!.connect());
        } catch (e: any) {
            if (e?.name !== 'NotFoundError') setError(e?.message ?? String(e));   // NotFound = user cancelled
        }
    }, []);

    return { device, connect, error };
}

export function useGlassPhotos(device: BluetoothRemoteGATTServer | null) {
    const [photos, setPhotos] = React.useState<GlassPhoto[]>([]);
    const [error, setError] = React.useState<string | null>(null);
    const controlRef = React.useRef<BluetoothRemoteGATTCharacteristic | null>(null);

    React.useEffect(() => {
        if (!device) return;
        let cancelled = false;
        let photo: BluetoothRemoteGATTCharacteristic | null = null;
        let onValue: ((e: Event) => void) | null = null;
        controlRef.current = null;
        (async () => {
            let firmware = '0.0.0';
            try {
                const info = await device.getPrimaryService('device_information');
                const value = await (await info.getCharacteristic('firmware_revision_string')).readValue();
                firmware = new TextDecoder().decode(value);
            } catch { /* old firmware */ }
            const newRotation = compareVersions(firmware, '2.1.1') >= 0;

            let previous = -1;
            let buffer = new Uint8Array(0);
            let orientation = 0;
            const onChunk = (id: number | null, data: Uint8Array) => {
                if (previous === -1) {
                    if (id !== 0) return;
                    previous = 0;
                    buffer = new Uint8Array(0);
                    if (newRotation) {
                        orientation = data[0];
                        data = data.slice(1);
                    }
                } else if (id === null) {
                    const angle = newRotation ? ([0, 90, 180, 270][orientation] ?? 0) : 180;
                    const jpeg = buffer;
                    previous = -1;
                    rotateImage(jpeg, angle).then((rotated) => {
                        if (!cancelled) setPhotos((p) => [{ data: rotated, timestamp: Date.now() }, ...p].slice(0, 30));
                    }, () => { /* corrupt transfer: drop this photo */ });
                    return;
                } else if (id !== previous + 1) {
                    previous = -1;                 // out of order: drop this image
                    return;
                } else {
                    previous = id;
                }
                const next = new Uint8Array(buffer.length + data.length);
                next.set(buffer);
                next.set(data, buffer.length);
                buffer = next;
            };

            const service = await device.getPrimaryService(OMI_SERVICE);
            const control = await service.getCharacteristic(PHOTO_CONTROL);
            photo = await service.getCharacteristic(PHOTO_DATA);
            onValue = (e) => {
                const array = new Uint8Array((e.target as BluetoothRemoteGATTCharacteristic).value!.buffer);
                if (array[0] === 0xff && array[1] === 0xff) onChunk(null, new Uint8Array());
                else onChunk(array[0] + (array[1] << 8), array.slice(2));
            };
            photo.addEventListener('characteristicvaluechanged', onValue);
            await photo.startNotifications();
            if (!cancelled) controlRef.current = control;
        })().catch((e: any) => {
            if (!cancelled) setError(`Couldn't set up the glasses camera: ${e?.message ?? e}`);
        });
        return () => {
            cancelled = true;
            if (photo && onValue) photo.removeEventListener('characteristicvaluechanged', onValue);
        };
    }, [device]);

    const takePhoto = React.useCallback(async () => {
        if (!controlRef.current) {
            setError('The glasses camera is not ready yet. Try again in a moment.');
            return;
        }
        setError(null);
        await controlRef.current.writeValue(new Uint8Array([0xff]));   // -1 = one photo now
    }, []);

    return { photos, takePhoto, error };
}

function compareVersions(v1: string, v2: string): number {
    const a = v1.split('.').map(Number), b = v2.split('.').map(Number);
    for (let i = 0; i < Math.max(a.length, b.length); i++) {
        if ((a[i] || 0) !== (b[i] || 0)) return (a[i] || 0) > (b[i] || 0) ? 1 : -1;
    }
    return 0;
}

function rotateImage(src: Uint8Array, angle: number): Promise<Uint8Array> {
    if (!angle) return Promise.resolve(src);
    return new Promise((resolve, reject) => {
        const img = new Image();
        const url = URL.createObjectURL(new Blob([src as BlobPart]));
        img.onerror = () => {
            URL.revokeObjectURL(url);
            reject(new Error('Not a valid image'));
        };
        img.onload = () => {
            URL.revokeObjectURL(url);
            const canvas = document.createElement('canvas');
            const ctx = canvas.getContext('2d')!;
            const sideways = angle === 90 || angle === 270;
            canvas.width = sideways ? img.height : img.width;
            canvas.height = sideways ? img.width : img.height;
            ctx.translate(canvas.width / 2, canvas.height / 2);
            ctx.rotate((angle * Math.PI) / 180);
            ctx.drawImage(img, -img.width / 2, -img.height / 2);
            canvas.toBlob((blob) => {
                if (!blob) return reject(new Error('Failed to rotate image'));
                blob.arrayBuffer().then((b) => resolve(new Uint8Array(b)));
            }, 'image/jpeg');
        };
        img.src = url;
    });
}

export function toBase64(src: Uint8Array) {
    let s = '';
    for (let i = 0; i < src.length; i++) s += String.fromCharCode(src[i]);
    return btoa(s);
}
