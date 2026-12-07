import { ArrowDownLeft, ArrowUpRight, CircleCheck, Clock3 } from "lucide-react"

import { Button } from "@/components/ui/button"
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"
import type {
  StockOrderDetails,
  StockSide,
  Transfer,
  TransferReceipt,
} from "@/lib/chat-api"

const money = new Intl.NumberFormat("it-IT", {
  style: "currency",
  currency: "EUR",
})
const time = new Intl.DateTimeFormat("it-IT", {
  hour: "2-digit",
  minute: "2-digit",
})
const quoteDate = new Intl.DateTimeFormat("it-IT", {
  day: "2-digit",
  month: "2-digit",
  year: "numeric",
  timeZone: "UTC",
})
const shares = new Intl.NumberFormat("it-IT", { maximumFractionDigits: 6 })

type DecisionProps = {
  busy: boolean
  onDecision: (confirmed: boolean) => void
}

type TransferCardProps = ({ transfer: Transfer } & DecisionProps) | { receipt: TransferReceipt }

function DecisionButtons({ busy, onDecision, label }: DecisionProps & { label: string }) {
  return (
    <CardFooter className="flex flex-wrap gap-2">
      <Button
        size="lg"
        variant="outline"
        className="min-h-11"
        disabled={busy}
        onClick={() => onDecision(false)}
      >
        Annulla
      </Button>
      <Button size="lg" className="min-h-11" disabled={busy} onClick={() => onDecision(true)}>
        {label}
      </Button>
    </CardFooter>
  )
}

function ConfirmationExpiry({ expiresAt }: { expiresAt: string }) {
  return (
    <p className="transfer-expiry">
      <Clock3 aria-hidden="true" /> Scade alle{" "}
      <time dateTime={expiresAt}>{time.format(new Date(expiresAt))}</time>
    </p>
  )
}

export function StockOrderCard({
  summary,
  side,
  details,
  ...decision
}: { summary: string; side: StockSide | null; details: StockOrderDetails | null } & DecisionProps) {
  const isSale = side === "sell"
  const Icon = isSale ? ArrowDownLeft : ArrowUpRight

  return (
    <Card className="transfer-card">
      {details ? (
        <>
          <CardHeader>
            <CardTitle className="flex items-center gap-2">
              <Icon aria-hidden="true" className="size-4 text-primary" />
              {isSale ? "Riepilogo vendita azioni" : "Riepilogo acquisto azioni"}
            </CardTitle>
            <CardDescription>Verifica i dati prima di confermare.</CardDescription>
          </CardHeader>
          <CardContent>
            <dl className="transfer-details tabular-nums">
              <div>
                <dt>{isSale ? "Conto di accredito" : "Conto di addebito"}</dt>
                <dd>{details.account}</dd>
              </div>
              <div>
                <dt>Titolo</dt>
                <dd>{details.name} ({details.symbol})</dd>
              </div>
              <div>
                <dt>Numero di azioni</dt>
                <dd>{shares.format(details.quantity_micros / 1_000_000)}</dd>
              </div>
              <div>
                <dt>Prezzo per azione</dt>
                <dd>{money.format(details.price_cents / 100)}</dd>
              </div>
              <div>
                <dt>Data quotazione</dt>
                <dd>
                  <time dateTime={details.quoted_on}>
                    {quoteDate.format(new Date(details.quoted_on))}
                  </time>
                </dd>
              </div>
              <div>
                <dt>Commissione</dt>
                <dd>{money.format(details.fee_cents / 100)}</dd>
              </div>
              <div className="transfer-total">
                <dt>{isSale ? "Totale da accreditare" : "Totale da addebitare"}</dt>
                <dd>{money.format(details.total_cents / 100)}</dd>
              </div>
            </dl>
            <ConfirmationExpiry expiresAt={details.expires_at} />
          </CardContent>
        </>
      ) : (
        <CardContent className="chat-text">{summary}</CardContent>
      )}
      <DecisionButtons
        {...decision}
        label={isSale ? "Conferma vendita" : "Conferma acquisto"}
      />
    </Card>
  )
}

export function TransferCard(props: TransferCardProps) {
  const receipt = "receipt" in props ? props.receipt : null
  const details = "receipt" in props ? props.receipt : props.transfer
  const iban =
    "receipt" in props
      ? props.receipt.masked_iban
      : props.transfer.iban.match(/.{1,4}/g)?.join(" ")
  const Icon = receipt ? CircleCheck : ArrowUpRight

  return (
    <Card className={receipt ? "transfer-card transfer-card-completed" : "transfer-card"}>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <Icon aria-hidden="true" className="size-4 text-primary" />
          {receipt ? "Bonifico completato" : "Riepilogo del bonifico"}
        </CardTitle>
        {!receipt && <CardDescription>Verifica i dati prima di confermare.</CardDescription>}
      </CardHeader>
      <CardContent>
        <dl className="transfer-details">
          <div>
            <dt>Conto di addebito</dt>
            <dd>{details.account}</dd>
          </div>
          <div>
            <dt>Beneficiario</dt>
            <dd>{details.beneficiary}</dd>
          </div>
          <div className="iban-row">
            <dt>IBAN</dt>
            <dd>{iban}</dd>
          </div>
          <div>
            <dt>Importo</dt>
            <dd>{money.format(details.amount_cents / 100)}</dd>
          </div>
          <div>
            <dt>Commissione</dt>
            <dd>{money.format(details.fee_cents / 100)}</dd>
          </div>
          <div className="transfer-total">
            <dt>{receipt ? "Addebito totale" : "Totale"}</dt>
            <dd>{money.format(details.total_cents / 100)}</dd>
          </div>
          {receipt && (
            <div>
              <dt>Riferimento</dt>
              <dd className="font-mono text-xs">{receipt.reference}</dd>
            </div>
          )}
        </dl>
        {"transfer" in props && <ConfirmationExpiry expiresAt={props.transfer.expires_at} />}
      </CardContent>
      {"receipt" in props ? (
        <CardFooter className="transfer-balance">
          <dl className="flex w-full flex-wrap items-baseline justify-between gap-2">
            <dt>Saldo disponibile</dt>
            <dd className="font-semibold tabular-nums">
              {money.format(props.receipt.balance_cents / 100)}
            </dd>
          </dl>
        </CardFooter>
      ) : (
        <DecisionButtons
          busy={props.busy}
          onDecision={props.onDecision}
          label="Conferma bonifico"
        />
      )}
    </Card>
  )
}
