import { ArrowUpRight, CircleCheck, Clock3 } from "lucide-react"

import { Button } from "@/components/ui/button"
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"
import type { StockSide, Transfer, TransferReceipt } from "@/lib/chat-api"

const money = new Intl.NumberFormat("it-IT", {
  style: "currency",
  currency: "EUR",
})
const time = new Intl.DateTimeFormat("it-IT", {
  hour: "2-digit",
  minute: "2-digit",
})

type DecisionProps = {
  busy: boolean
  onDecision: (confirmed: boolean) => void
}

type TransferCardProps = ({ transfer: Transfer } & DecisionProps) | { receipt: TransferReceipt }

function DecisionButtons({ busy, onDecision, label }: DecisionProps & { label: string }) {
  return (
    <CardFooter className="flex flex-wrap gap-2">
      <Button size="lg" variant="outline" disabled={busy} onClick={() => onDecision(false)}>
        Annulla
      </Button>
      <Button size="lg" disabled={busy} onClick={() => onDecision(true)}>
        {label}
      </Button>
    </CardFooter>
  )
}

export function StockOrderCard({
  summary,
  side,
  ...decision
}: { summary: string; side: StockSide | null } & DecisionProps) {
  return (
    <Card className="transfer-card">
      <CardContent className="chat-text">{summary}</CardContent>
      <DecisionButtons
        {...decision}
        label={side === "sell" ? "Conferma vendita" : "Conferma acquisto"}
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
        <CardDescription>
          {receipt
            ? "Ricevuta del bonifico simulato"
            : "Verifica i dati prima di confermare la simulazione."}
        </CardDescription>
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
        {"transfer" in props && (
          <p className="transfer-expiry">
            <Clock3 aria-hidden="true" /> Scade alle{" "}
            {time.format(new Date(props.transfer.expires_at))}
          </p>
        )}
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
