// Take or pick a photo and shrink it to a JPEG small enough to send to the Pi.
import * as ImagePicker from 'expo-image-picker';
import { ImageManipulator, SaveFormat } from 'expo-image-manipulator';

const MAX_WIDTH = 1024;

export type PhotoSource = 'camera' | 'library';

/** Returns base64 JPEG (no data: prefix), or null if the user cancelled. Throws on no permission. */
export async function getPhoto(source: PhotoSource): Promise<string | null> {
    const permission = source === 'camera'
        ? await ImagePicker.requestCameraPermissionsAsync()
        : await ImagePicker.requestMediaLibraryPermissionsAsync();
    if (!permission.granted) {
        throw new Error(source === 'camera'
            ? 'Camera permission is needed to photograph a person.'
            : 'Photo library permission is needed to choose a photo.');
    }

    const options: ImagePicker.ImagePickerOptions = { mediaTypes: ['images'], quality: 0.9 };
    const result = source === 'camera'
        ? await ImagePicker.launchCameraAsync(options)
        : await ImagePicker.launchImageLibraryAsync(options);
    if (result.canceled || !result.assets?.length) return null;

    const asset = result.assets[0];
    const context = ImageManipulator.manipulate(asset.uri);
    if (asset.width > MAX_WIDTH) context.resize({ width: MAX_WIDTH, height: null });
    const rendered = await context.renderAsync();
    const saved = await rendered.saveAsync({ format: SaveFormat.JPEG, compress: 0.85, base64: true });
    if (!saved.base64) throw new Error('Could not read the photo.');
    return saved.base64;
}
