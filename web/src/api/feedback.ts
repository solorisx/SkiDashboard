import type { components } from "../generated/api";
import { api } from "./client";

export type Feedback = components["schemas"]["FeedbackIn"];

export async function sendFeedback(body: Feedback) {
  await api.POST("/api/v1/feedback", { body });
}
