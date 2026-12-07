export type Chat = {
  profile: { name: string; account: string; plan: string }
  opened_at: string
  context: string
}

export type ProfileOption = {
  id: string
  name: string
  starting_balance_cents: number
  transfer_fee_cents: number | null
  other_atm_fee_cents: number | null
}

type TransferAmounts = {
  account: string
  beneficiary: string
  amount_cents: number
  fee_cents: number
  total_cents: number
}

export type Transfer = TransferAmounts & {
  iban: string
  expires_at: string
}

export type TransferReceipt = TransferAmounts & {
  reference: string
  masked_iban: string
  balance_cents: number
}

export type StockSide = "buy" | "sell"

export type StockOrderDetails = {
  account: string
  symbol: string
  name: string
  quantity_micros: number
  price_cents: number
  fee_cents: number
  total_cents: number
  quoted_on: string
  expires_at: string
}

export type Turn = {
  text: string
  pending_reference: string | null
  transfer: Transfer | null
  status: "reply" | "cancelled" | "booked" | "rejected" | "uncertain"
  receipt_reference: string | null
  receipt: TransferReceipt | null
  stock_side: StockSide | null
  stock_order: StockOrderDetails | null
}

export class ApiError extends Error {
  status: number

  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

async function request<T>(
  path: string,
  method = "GET",
  body?: object,
  context?: string
): Promise<T> {
  const headers = new Headers()
  if (body) headers.set("Content-Type", "application/json")
  if (context) headers.set("X-Chat-Context", context)
  const response = await fetch(`/api${path}`, {
    method,
    headers,
    body: body ? JSON.stringify(body) : undefined,
  }).catch(() => {
    throw new ApiError(
      0,
      "Collegamento al server interrotto. Riprova tra poco."
    )
  })
  if (!response.ok) {
    const error = await response.json().catch(() => null)
    const detail = typeof error?.detail === "string" ? error.detail : null
    throw new ApiError(
      response.status,
      detail ?? "Impossibile completare la richiesta."
    )
  }
  if (response.status === 204) return undefined as T
  return response.json()
}

export const chatApi = {
  profiles: () => request<ProfileOption[]>("/profile-options"),
  open: (profile: string) => request<Chat>("/session", "POST", { profile }),
  session: () =>
    request<{ chat: Chat; pending: Turn | null; decision: Turn | null }>(
      "/session"
    ),
  close: (context: string) =>
    request<void>("/session", "DELETE", undefined, context),
  send: (context: string, text: string) =>
    request<Turn>("/messages", "POST", { text }, context),
  decide: (context: string, reference: string, confirmed: boolean) =>
    request<Turn>(
      "/operations/decision",
      "POST",
      { reference, confirmed },
      context
    ),
  receipt: (context: string, reference: string) =>
    request<Turn>(`/receipts/${reference}`, "GET", undefined, context),
}
