/** One value of an action, exactly as submitted. Lists and objects, such as several
 * destinations with their addresses, get one line per field; line breaks inside a text
 * stay visible as \n there, so a value cannot pretend to be another field. */
export function ActionValue({ value }: { value: unknown }) {
  if (typeof value === 'string') return value;
  if (value === null || typeof value !== 'object') return JSON.stringify(value);
  return <pre className="grant-action-value">{JSON.stringify(value, null, 2)}</pre>;
}
