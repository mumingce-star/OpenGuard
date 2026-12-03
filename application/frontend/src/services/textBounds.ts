// Pydantic character limits count Unicode code points. Reject oversized input before allocating.
export function boundedText(value: unknown, maximum: number, minimum = 1): value is string {
  if (typeof value !== 'string' || value.length > maximum * 2) return false;
  const length = Array.from(value).length;
  return length >= minimum && length <= maximum;
}
