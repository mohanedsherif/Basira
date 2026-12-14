// The native OCR module, or null where it is not compiled in (Expo Go, web, an older build).
// Callers must treat null as "no on-device OCR here" and never fake a result.
import { requireOptionalNativeModule } from 'expo';

export default requireOptionalNativeModule('BasiraOcr');
