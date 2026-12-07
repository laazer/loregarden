/** The autopilot of a parent ticket (`GET /api/tickets/{id}/autopilot`), any kind of parent. */
export const ticketAutopilotKey = (ticketId: string) => ["ticket-autopilot", ticketId] as const;
