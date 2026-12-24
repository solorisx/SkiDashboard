import { translator } from ".";
import { en } from "./en";

// The texts of the feedback screen, loaded with it and not with the app
export const { t } = translator({
  ...en,
  "feedback.intro": "It goes to the person who builds Slopelog.",
  "feedback.label": "What happened, or what would you like?",
  "feedback.hint": "A missing lift, a wrong number, a page you didn't understand",
  "feedback.count": "{count} of 4 000 characters",
  "feedback.with": "Sent with it",
  "feedback.account": "Account number",
  "feedback.email": "Email address",
  "feedback.emailValue": "Your account's, for an answer",
  "feedback.page": "Page",
  "feedback.noPage": "Not about one page",
  "feedback.version": "App version",
  "feedback.versionValue": "The one running now",
  "feedback.browser": "Browser",
  "feedback.browserShow": "Show what your browser says about itself",
  "feedback.send": "Send",
  "feedback.sending": "Sending…",
  "feedback.empty": "Write something first.",
  "feedback.long": "Too long to send. Shorten it to 4 000 characters.",
  "feedback.offline": "Not sent: Slopelog can't be reached. Check your connection and send again.",
  "feedback.tooMany": "Not sent: that's enough messages for now. Try again later.",
  "feedback.mailFailed": "Not sent: the mail didn't go out. Try again in a while.",
  "feedback.failed": "Not sent: something went wrong. Reload the page and try again.",
  "feedback.other": "You can also write to",
  "feedback.sent": "Sent. Thank you.",
  "feedback.back": "Back to the page",
  "feedback.again": "Write another",
} as const);
