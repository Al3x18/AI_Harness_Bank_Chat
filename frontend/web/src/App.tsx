import { useEffect, useLayoutEffect, useState, type FormEvent } from "react"
import {
  ArrowLeft,
  ArrowRight,
  ArrowUp,
  ArrowUpRight,
  BookUser,
  BadgeCheck,
  Banknote,
  CreditCard,
  CircleHelp,
  Landmark,
  List,
  Repeat2,
  Wallet,
} from "lucide-react"

import { StockOrderCard, TransferCard } from "@/components/transfer-card"
import { Alert, AlertDescription } from "@/components/ui/alert"
import { Bubble, BubbleContent } from "@/components/ui/bubble"
import { Button } from "@/components/ui/button"
import { Field, FieldGroup } from "@/components/ui/field"
import {
  InputGroup,
  InputGroupAddon,
  InputGroupButton,
  InputGroupInput,
} from "@/components/ui/input-group"
import { Marker, MarkerContent } from "@/components/ui/marker"
import { Message, MessageContent, MessageFooter } from "@/components/ui/message"
import {
  MessageScroller,
  MessageScrollerButton,
  MessageScrollerContent,
  MessageScrollerItem,
  MessageScrollerProvider,
  MessageScrollerViewport,
  useMessageScroller,
} from "@/components/ui/message-scroller"
import { Spinner } from "@/components/ui/spinner"
import { ApiError, chatApi, type Chat, type ProfileOption, type Turn } from "@/lib/chat-api"

const suggestions = [
  { label: "Aiuto", text: "Cosa puoi fare in questa chat?", icon: CircleHelp },
  { label: "Saldo disponibile", text: "Quanto ho sul conto?", icon: Wallet },
  {
    label: "Ultimi movimenti",
    text: "Mostrami gli ultimi tre movimenti",
    icon: List,
  },
  {
    label: "Commissioni ATM",
    text: "Quanto costa un prelievo ATM?",
    icon: Banknote,
  },
  {
    label: "Cambio valuta",
    text: "Qual è il cambio euro dollaro?",
    icon: Repeat2,
  },
  { label: "La mia rubrica", text: "Mostrami la mia rubrica", icon: BookUser },
  { label: "Azioni disponibili", text: "Quali azioni posso acquistare?", icon: List },
  { label: "Le mie azioni", text: "Mostrami le mie azioni", icon: Wallet },
]

const localDate = new Intl.DateTimeFormat("it-IT", { dateStyle: "long" })
const localTime = new Intl.DateTimeFormat("it-IT", { timeStyle: "short" })
const euro = new Intl.NumberFormat("it-IT", {
  style: "currency",
  currency: "EUR",
  minimumFractionDigits: 0,
  useGrouping: "always",
})
const feeEuro = new Intl.NumberFormat("it-IT", { style: "currency", currency: "EUR" })

function displayFee(cents: number | null) {
  return cents === null ? "—" : feeEuro.format(cents / 100)
}
type Entry = {
  id: string
  role: "user" | "assistant"
  text: string
  at: string
  turn?: Turn
}

function entry(role: Entry["role"], text: string, turn?: Turn): Entry {
  return {
    id: crypto.getRandomValues(new Uint32Array(4)).join("-"),
    role,
    text,
    at: new Date().toISOString(),
    turn,
  }
}

function ScrollToLatest({ sentMessageId }: { sentMessageId?: string }) {
  const { scrollToEnd } = useMessageScroller()

  useLayoutEffect(() => {
    if (sentMessageId) scrollToEnd({ behavior: "instant" })
  }, [scrollToEnd, sentMessageId])

  return null
}

function App() {
  const [chat, setChat] = useState<Chat | null>(null)
  const [profiles, setProfiles] = useState<ProfileOption[]>([])
  const [messages, setMessages] = useState<Entry[]>([])
  const [pending, setPending] = useState<Turn | null>(null)
  const [draft, setDraft] = useState("")
  const [starting, setStarting] = useState(true)
  const [busy, setBusy] = useState<
    "profile" | "message" | "decision" | "receipt" | null
  >(null)
  const [error, setError] = useState("")

  useEffect(() => {
    let active = true
    async function load() {
      try {
        const options = await chatApi.profiles()
        if (!active) return
        setProfiles(options)
        const restored = await chatApi.session()
        if (active) {
          setChat(restored.chat)
          setPending(restored.pending)
          const decision = restored.decision
          if (decision && !restored.pending) {
            setMessages([entry("assistant", decision.text, decision)])
          }
        }
      } catch (err) {
        if (active && !(err instanceof ApiError && err.status === 401)) {
          setError(
            "La demo non è raggiungibile. Avvia il server Python e ricarica la pagina."
          )
        }
      } finally {
        if (active) setStarting(false)
      }
    }
    void load()
    return () => {
      active = false
    }
  }, [])

  function clearChat() {
    setChat(null)
    setMessages([])
    setPending(null)
    setDraft("")
  }

  function reportError(err: unknown) {
    if (err instanceof ApiError && err.status === 401) clearChat()
    setError(
      err instanceof Error
        ? err.message
        : "Impossibile completare la richiesta."
    )
  }

  async function openProfile(profile: string) {
    if (busy) return
    setBusy("profile")
    setError("")
    try {
      clearChat()
      setChat(await chatApi.open(profile))
    } catch (err) {
      reportError(err)
    } finally {
      setBusy(null)
    }
  }

  async function switchProfile() {
    if (!chat || busy) return
    setBusy("profile")
    setError("")
    try {
      await chatApi.close(chat.context)
      clearChat()
    } catch (err) {
      reportError(err)
    } finally {
      setBusy(null)
    }
  }

  async function send(text: string) {
    const message = text.trim()
    if (!chat || busy || pending || !message) return
    setBusy("message")
    setError("")
    setDraft("")
    setMessages((items) => [...items, entry("user", message)])
    try {
      const turn = await chatApi.send(chat.context, message)
      if (turn.pending_reference) {
        setPending(turn)
      } else {
        setMessages((items) => [...items, entry("assistant", turn.text, turn)])
      }
    } catch (err) {
      setDraft(message)
      reportError(err)
    } finally {
      setBusy(null)
    }
  }

  async function decide(confirmed: boolean) {
    if (!chat || busy || !pending?.pending_reference) return
    setBusy("decision")
    setError("")
    const reference = pending.pending_reference
    try {
      const turn = await chatApi.decide(chat.context, reference, confirmed)
      setPending(null)
      setMessages((items) => [...items, entry("assistant", turn.text, turn)])
    } catch (err) {
      // Dopo una conferma interrotta la UI consente di verificare la ricevuta.
      if (
        confirmed &&
        err instanceof ApiError &&
        (err.status === 0 || err.status >= 500)
      ) {
        setPending(null)
        const turn: Turn = {
          text: "L’esito dell’operazione è da verificare.",
          status: "uncertain",
          receipt_reference: reference,
          pending_reference: null,
          transfer: null,
          receipt: null,
          stock_side: null,
        }
        setMessages((items) => [...items, entry("assistant", turn.text, turn)])
      } else {
        reportError(err)
      }
    } finally {
      setBusy(null)
    }
  }

  async function verifyReceipt(reference: string) {
    if (!chat || busy) return
    setBusy("receipt")
    setError("")
    try {
      const turn = await chatApi.receipt(chat.context, reference)
      setMessages((items) => [...items, entry("assistant", turn.text, turn)])
    } catch (err) {
      reportError(err)
    } finally {
      setBusy(null)
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    void send(draft)
  }

  return (
    <div className="bank-shell">
      <aside className="bank-sidebar" aria-label="Banca Demo">
        <div className="brand">
          <div className="brand-mark">
            <Landmark aria-hidden="true" />
          </div>
          <div>
            <strong>Banca Demo</strong>
            <span>Area riservata</span>
          </div>
        </div>
        <div className="sidebar-account">
          <CreditCard aria-hidden="true" />
          <div>
            <strong>{chat?.profile.plan ?? "Conto demo"}</strong>
            <span>{chat?.profile.account ?? "Seleziona un profilo"}</span>
          </div>
        </div>
        {chat && (
          <Button
            variant="ghost"
            size="lg"
            className="justify-start"
            disabled={!!busy}
            onClick={switchProfile}
          >
            <ArrowLeft data-icon="inline-start" /> Cambia profilo
          </Button>
        )}
        <p className="sidebar-note">
          Prototipo universitario
          <br />
          Dati e bonifici simulati
        </p>
      </aside>
      <main className="bank-main">
        <header className="chat-header">
          <div className="header-content">
            <div className="header-heading">
              <div className="header-mobile-mark">
                <Landmark aria-hidden="true" />
              </div>
              <div>
                <h1>Assistente</h1>
                <p>
                  {chat
                    ? `${chat.profile.plan} · ${chat.profile.account}`
                    : "Banca Demo"}
                </p>
              </div>
            </div>
            {chat && (
              <Button
                variant="outline"
                size="lg"
                className="mobile-switch"
                disabled={!!busy}
                onClick={switchProfile}
              >
                Cambia profilo
              </Button>
            )}
          </div>
        </header>
        {chat ? (
          <>
            <div className="chat-body">
              <MessageScrollerProvider autoScroll>
                <MessageScroller>
                  <MessageScrollerViewport aria-label="Conversazione">
                    <MessageScrollerContent
                      className="chat-content"
                      role="log"
                      aria-live="polite"
                    >
                      <MessageScrollerItem messageId="date">
                        <Marker variant="separator">
                          <MarkerContent>
                            <time dateTime={chat.opened_at}>
                              {localDate.format(new Date(chat.opened_at))} ·{" "}
                              {localTime.format(new Date(chat.opened_at))}
                            </time>
                          </MarkerContent>
                        </Marker>
                      </MessageScrollerItem>
                      <MessageScrollerItem messageId="welcome">
                        <section className="welcome">
                          <div className="welcome-mark">
                            <Landmark aria-hidden="true" />
                          </div>
                          <h2>
                            Ciao {chat.profile.name},<br />
                            cosa posso fare per te?
                          </h2>
                          <p>
                            Chiedi informazioni sul conto o simula bonifici
                            e ordini di azioni.
                          </p>
                        </section>
                      </MessageScrollerItem>
                      {messages.map((item) => (
                        <MessageScrollerItem key={item.id} messageId={item.id}>
                          <Message
                            align={item.role === "user" ? "end" : "start"}
                          >
                            <MessageContent>
                              {item.turn?.receipt ? (
                                <TransferCard receipt={item.turn.receipt} />
                              ) : (
                                <Bubble
                                  variant={
                                    item.role === "user" ? "secondary" : "ghost"
                                  }
                                >
                                  <BubbleContent className="chat-text">
                                    {item.turn?.status === "uncertain"
                                      ? "L’esito dell’operazione è da verificare."
                                      : item.text}
                                  </BubbleContent>
                                </Bubble>
                              )}
                              {item.turn?.status === "uncertain" &&
                                item.turn.receipt_reference && (
                                  <Button
                                    variant="outline"
                                    className="w-fit"
                                    disabled={!!busy}
                                    onClick={() =>
                                      void verifyReceipt(
                                        item.turn!.receipt_reference!
                                      )
                                    }
                                  >
                                    Verifica ricevuta{" "}
                                    <ArrowUpRight data-icon="inline-end" />
                                  </Button>
                                )}
                              <MessageFooter>
                                <time dateTime={item.at}>
                                  {localTime.format(new Date(item.at))}
                                </time>
                              </MessageFooter>
                            </MessageContent>
                          </Message>
                        </MessageScrollerItem>
                      ))}
                      {pending?.pending_reference && (
                        <MessageScrollerItem messageId="pending">
                          {pending.transfer ? (
                            <TransferCard
                              transfer={pending.transfer}
                              busy={!!busy}
                              onDecision={(choice) => void decide(choice)}
                            />
                          ) : (
                            <StockOrderCard
                              summary={pending.text}
                              side={pending.stock_side}
                              busy={!!busy}
                              onDecision={(choice) => void decide(choice)}
                            />
                          )}
                        </MessageScrollerItem>
                      )}
                      {busy === "message" && (
                        <MessageScrollerItem messageId="wait">
                          <p className="waiting">
                            <Spinner /> Sto consultando i dati…
                          </p>
                        </MessageScrollerItem>
                      )}
                    </MessageScrollerContent>
                  </MessageScrollerViewport>
                  <ScrollToLatest
                    sentMessageId={messages.findLast((item) => item.role === "user")?.id}
                  />
                  <MessageScrollerButton aria-label="Vai agli ultimi messaggi" />
                </MessageScroller>
              </MessageScrollerProvider>
            </div>
            <footer className="chat-footer">
              <div className="composer">
                {error && (
                  <Alert variant="destructive">
                    <AlertDescription>{error}</AlertDescription>
                  </Alert>
                )}
                <div className="suggestions" role="group" aria-label="Domande rapide">
                  {suggestions.map(({ label, text, icon: Icon }) => (
                    <Button
                      key={label}
                      variant="outline"
                      size="lg"
                      disabled={!!busy || !!pending}
                      onClick={() => void send(text)}
                    >
                      <Icon data-icon="inline-start" /> {label}
                    </Button>
                  ))}
                </div>
                <form onSubmit={submit}>
                  <FieldGroup>
                    <Field data-disabled={!!pending}>
                      <InputGroup className="composer-input">
                        <InputGroupInput
                          aria-label="Messaggio"
                          value={draft}
                          onChange={(event) => setDraft(event.target.value)}
                          maxLength={1500}
                          disabled={!!pending}
                          placeholder={
                            pending
                              ? "Conferma o annulla il bonifico"
                              : "Scrivi un messaggio…"
                          }
                        />
                        <InputGroupAddon align="inline-end">
                          <InputGroupButton
                            type="submit"
                            size="icon-sm"
                            variant="default"
                            aria-label="Invia messaggio"
                            disabled={!!busy || !!pending || !draft.trim()}
                          >
                            <ArrowUp aria-hidden="true" />
                          </InputGroupButton>
                        </InputGroupAddon>
                      </InputGroup>
                    </Field>
                  </FieldGroup>
                </form>
                <p className="composer-note">
                  Ambiente universitario · Dati sintetici
                </p>
              </div>
            </footer>
          </>
        ) : (
          <section className="profile-screen" aria-labelledby="profile-title">
            <div className="profile-inner">
              <div className="welcome-mark">
                <Landmark aria-hidden="true" />
              </div>
              <h2 id="profile-title">Scegli un conto demo</h2>
              <p>
                Apri la chat per consultare il conto e provare un bonifico
                simulato.
              </p>
              {error && (
                <Alert variant="destructive">
                  <AlertDescription>{error}</AlertDescription>
                </Alert>
              )}
              {starting ? (
                <p className="waiting">
                  <Spinner /> Caricamento…
                </p>
              ) : (
                <div className="profile-options">
                  {profiles.map((profile, index) => (
                    <Button
                      key={profile.id}
                      variant="outline"
                      className="profile-option"
                      disabled={!!busy}
                      onClick={() => void openProfile(profile.id)}
                    >
                      {index === 0 ? (
                        <Wallet data-icon="inline-start" />
                      ) : (
                        <BadgeCheck data-icon="inline-start" />
                      )}
                      <span className="profile-option-copy">
                        <strong>{profile.name}</strong>
                        <span className="profile-option-subtitle">
                          <span>
                            Saldo iniziale {euro.format(profile.starting_balance_cents / 100)}
                          </span>
                          <span>
                            Bonifico {displayFee(profile.transfer_fee_cents)}
                            {" · "}ATM altre banche {displayFee(profile.other_atm_fee_cents)}
                          </span>
                        </span>
                      </span>
                      {busy ? (
                        <Spinner data-icon="inline-end" />
                      ) : (
                        <ArrowRight data-icon="inline-end" />
                      )}
                    </Button>
                  ))}
                </div>
              )}
            </div>
          </section>
        )}
      </main>
    </div>
  )
}

export default App
