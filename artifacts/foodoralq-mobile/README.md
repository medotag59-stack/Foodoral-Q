# FoodoralQ Mobile

Customer app for Android and iOS. It uses the existing FoodoralQ HTTP API and
does not contain a separate restaurant catalog or order database.

## Development

Start the `artifacts/foodoralq-mobile: expo` workflow. The development command
uses the Replit development domain on port 5000 when it is available. Outside
Replit, set `EXPO_PUBLIC_FOODORALQ_API_URL` to the reachable FoodoralQ server
URL before starting Expo. The server URL can also be changed in Account →
Settings. Do not put credentials or secrets in this public app setting.

## Android and iOS installation builds

An Expo/EAS build profile is included in `eas.json`. After connecting an Expo
account and configuring the public API URL for the intended environment:

```sh
eas build --platform android --profile preview
eas build --platform ios --profile production
```

The Android preview profile requests an APK for direct testing. The iOS build
requires an Apple Developer account and Apple signing credentials. Store
submission additionally requires the corresponding Google Play or App Store
developer accounts, store listings, and review. No APK, IPA, or store release
is produced by the Replit development preview.

## Current account data

Order history, favorites, cart, and customer details are stored on the device.
The current backend has public restaurant/menu/order-submission/tracking routes
but no customer sign-in or synchronized customer-history endpoint.
