// Test double for 'react-native' in the component tests: host components are plain names, so the
// rendered tree can be searched and their callbacks (onLoad, onValueChange, onPress) invoked.
export const View = 'View';
export const Text = 'Text';
export const Image = 'Image';
export const Switch = 'Switch';
export const Pressable = 'Pressable';
export const ScrollView = 'ScrollView';
export const TextInput = 'TextInput';
export const ActivityIndicator = 'ActivityIndicator';

export const StyleSheet = {
  create: (styles) => styles,
  absoluteFill: { position: 'absolute', left: 0, right: 0, top: 0, bottom: 0 },
  flatten(style) {
    if (!style) return {};
    if (Array.isArray(style)) return Object.assign({}, ...style.map((s) => StyleSheet.flatten(s)));
    return style;
  },
};

// The app state the operating system reports; tests change it with AppState.set(...).
const listeners = new Set();
export const AppState = {
  currentState: 'active',
  addEventListener(type, listener) {
    if (type !== 'change') throw new Error(`unexpected AppState event ${type}`);
    listeners.add(listener);
    return { remove: () => listeners.delete(listener) };
  },
  set(state) {
    this.currentState = state;
    for (const listener of [...listeners]) listener(state);
  },
  listenerCount: () => listeners.size,
};

export const Platform = { OS: 'android', select: (options) => options.android ?? options.default };

export default { View, Text, Image, Switch, Pressable, ScrollView, TextInput, ActivityIndicator, StyleSheet, AppState, Platform };
