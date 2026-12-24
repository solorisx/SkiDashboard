import { translator } from ".";
import { en } from "./en";

// The texts of the feedback screen, loaded with it and not with the app
export const { t } = translator({
  ...en,
  "feedback.intro": "It goes to the person who builds Slopelog.",
  "feedback.label": "What happened, or what would you like?",
  "feedback.hint": "A missing lift, a wrong number, a page you didn't understand",
  "feedback.count": "{count} of 4 000 characters",
  "feedback.with": "Sent with it: your account number, email address, this page, the app version and your browser.",
  "feedback.account": "Account number",
  "feedback.page": "Page",
  "feedback.noPage": "Not about one page",
  "feedback.browser": "Browser",
  "feedback.send": "Send",
  "feedback.sending": "Sending…",
  "feedback.empty": "Write something first.",
  "feedback.long": "Too long to send. Shorten it to 4 000 characters.",
  "feedback.unclear": "We can't tell whether it was sent: no clear answer came back.",
  "feedback.tooMany": "Not sent: that's enough messages for now. Try again later.",
  "feedback.mailFailed": "Not sent: the mail didn't go out. Try again in a while.",
  "feedback.failed": "Not sent: something went wrong.",
  "feedback.other": "Your text is still here. You can also write to",
  "feedback.sent": "Sent. Thank you.",
  "feedback.back": "Back to the page",
  "feedback.again": "Write another",
} as const);
