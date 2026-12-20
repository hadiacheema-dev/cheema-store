import { business } from "../business";

export default function TrainingIndicator({ className = "" }) {
  return <p className={`training-indicator ${className}`.trim()}>{business.trainingLabel}</p>;
}
