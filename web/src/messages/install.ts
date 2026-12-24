import { translator } from ".";
import { en } from "./en";

// The texts of installing, loaded with the card and the row and not with the app
export const { t } = translator({
  ...en,
  "install.title": "Slopelog on your home screen",
  "install.text": "Opens like an app.",
  "install.button": "Install",
  "install.how": "Show me how",
  "install.close": "Close",
  "install.row": "Install the app",
  "install.share": "Tap Share",
  "install.shareNote": "In newer versions behind the three dots",
  "install.add": "Choose Add to Home Screen; you may have to scroll or tap View More",
  "install.open": "Open Slopelog there once while you have a signal, and sign in if asked",
  "install.menu": "Open your browser's menu and choose Install app or Add to Home screen.",
});
