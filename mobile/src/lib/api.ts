// Client for the Basira Pi's mobile API (src/basira/mobile_api.py).
import { normalizeAddress, Settings } from './settings';

export type Person = { name: string; samples: number; updated: number };
export type Info = { name: string; faces: number; camera: boolean };
export type EnrollResult = { ok: boolean; message: string };

export class ApiError extends Error {}

export class BasiraApi {
    readonly base: string;
    private readonly code: string;

    constructor(settings: Settings) {
        this.base = normalizeAddress(settings.address);
        this.code = settings.code.trim().toUpperCase();
    }

    get configured() {
        return !!this.base && !!this.code;
    }

    get authHeader() {
        return { Authorization: `Bearer ${this.code}` };
    }

    private async request(method: string, path: string, body?: object, timeoutMs = 20000) {
        if (!this.configured) throw new ApiError('Set the Basira address and pairing code in Settings.');
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), timeoutMs);
        let res: Response;
        try {
            res = await fetch(this.base + path, {
                method,
                headers: { ...this.authHeader, ...(body ? { 'Content-Type': 'application/json' } : {}) },
                body: body ? JSON.stringify(body) : undefined,
                signal: controller.signal,
            });
        } catch {
            throw new ApiError(`Can't reach Basira at ${this.base}. Is the phone on the same WiFi?`);
        } finally {
            clearTimeout(timer);
        }
        const data = await res.json().catch(() => ({}));
        if (res.status === 401) throw new ApiError('Wrong pairing code. Check it in Settings.');
        return { status: res.status, data };
    }

    async info(): Promise<Info> {
        const { status, data } = await this.request('GET', '/api/info', undefined, 6000);
        if (status !== 200) throw new ApiError(data.error ?? `Error ${status}`);
        return data;
    }

    async people(): Promise<Person[]> {
        const { status, data } = await this.request('GET', '/api/faces');
        if (status !== 200) throw new ApiError(data.error ?? `Error ${status}`);
        return data.people;
    }

    photoUri(name: string) {
        // code in the URL: <Image> on web can't send an Authorization header
        return `${this.base}/api/faces/photo?name=${encodeURIComponent(name)}&code=${this.code}`;
    }

    /** Save a face from a JPEG (base64, no data: prefix). */
    async addFace(name: string, imageBase64: string): Promise<EnrollResult> {
        return this.enroll('/api/faces', { name, image: imageBase64 });
    }

    /** Save the face the glasses are looking at right now. */
    async captureFace(name: string): Promise<EnrollResult> {
        return this.enroll('/api/faces/capture', { name });
    }

    async removeFace(name: string): Promise<number> {
        const { status, data } = await this.request('DELETE', `/api/faces?name=${encodeURIComponent(name)}`);
        if (status !== 200) throw new ApiError(data.error ?? `Error ${status}`);
        return data.removed;
    }

    private async enroll(path: string, body: object): Promise<EnrollResult> {
        const { status, data } = await this.request('POST', path, body, 45000);
        if (status === 200 || status === 422) return { ok: status === 200, message: data.message };
        throw new ApiError(data.error ?? `Error ${status}`);
    }
}
