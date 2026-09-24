// Ported from omiGlass (third_party/omi/omiGlass/sources/app/components/RoundButton.tsx, MIT).
// Changes: no react-native-typography dependency; accessibility label/role for screen readers.
import * as React from 'react';
import { ActivityIndicator, Platform, Pressable, StyleProp, Text, View, ViewStyle } from 'react-native';
import { Theme } from '../lib/theme';

export type RoundButtonSize = 'large' | 'normal' | 'small';
const sizes: { [key in RoundButtonSize]: { height: number, fontSize: number, hitSlop: number, pad: number } } = {
    large: { height: 48, fontSize: 19, hitSlop: 0, pad: Platform.OS === 'ios' ? 0 : -1 },
    normal: { height: 36, fontSize: 16, hitSlop: 8, pad: Platform.OS === 'ios' ? 1 : -2 },
    small: { height: 28, fontSize: 14, hitSlop: 12, pad: Platform.OS === 'ios' ? -1 : -1 }
};

export type RoundButtonDisplay = 'default' | 'inverted' | 'danger';
const displays: { [key in RoundButtonDisplay]: { textColor: string, backgroundColor: string, borderColor: string } } = {
    default: { backgroundColor: '#fff', borderColor: '#fff', textColor: 'black' },
    inverted: { backgroundColor: 'transparent', borderColor: Theme.divider, textColor: Theme.text },
    danger: { backgroundColor: 'transparent', borderColor: Theme.warning, textColor: Theme.warning },
};

export const RoundButton = React.memo(function RoundButton(props: {
    size?: RoundButtonSize,
    display?: RoundButtonDisplay,
    title: string,
    style?: StyleProp<ViewStyle>,
    disabled?: boolean,
    loading?: boolean,
    onPress?: () => void,
    action?: () => Promise<any>,
}) {
    const [loading, setLoading] = React.useState(false);
    const doLoading = props.loading !== undefined ? props.loading : loading;
    const { onPress, action } = props;
    const doAction = React.useCallback(() => {
        if (onPress) {
            onPress();
            return;
        }
        if (action) {
            setLoading(true);
            (async () => {
                try {
                    await action();
                } finally {
                    setLoading(false);
                }
            })();
        }
    }, [onPress, action]);

    const size = sizes[props.size || 'large'];
    const display = displays[props.display || 'default'];

    return (
        <Pressable
            accessibilityRole="button"
            accessibilityLabel={props.title}
            accessibilityState={{ disabled: !!(doLoading || props.disabled), busy: doLoading }}
            disabled={doLoading || props.disabled}
            hitSlop={size.hitSlop}
            style={(p) => ([
                {
                    borderWidth: 1,
                    borderRadius: size.height / 2,
                    backgroundColor: display.backgroundColor,
                    borderColor: display.borderColor,
                    opacity: props.disabled ? 0.5 : 1
                },
                { opacity: p.pressed ? 0.8 : 1 },
                props.style])}
            onPress={doAction}
        >
            <View style={{ height: size.height - 2, alignItems: 'center', justifyContent: 'center', minWidth: 64, paddingHorizontal: 16 }}>
                {doLoading && (
                    <View style={{ position: 'absolute', left: 0, right: 0, bottom: 0, top: 0, alignItems: 'center', justifyContent: 'center' }}>
                        <ActivityIndicator color={display.textColor} size='small' />
                    </View>
                )}
                <Text style={{ marginTop: size.pad, opacity: doLoading ? 0 : 1, color: display.textColor, fontSize: size.fontSize, fontWeight: '600', includeFontPadding: false }} numberOfLines={1}>{props.title}</Text>
            </View>
        </Pressable>
    );
});
