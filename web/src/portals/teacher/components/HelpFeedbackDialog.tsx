/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V3 */
import { useState, type FormEvent } from "react"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Modal } from "@/components/ui/modal"
import { Textarea } from "@/components/ui/textarea"
import { useToast } from "@/components/ui/toast"
import { contactFailureCopy, sendContactMessage } from "@/portals/marketing/contact-api"

/** Matches the server's `/api/contact` limit. */
export const FEEDBACK_MAX_LENGTH = 2000

const EMAIL_SHAPE = /^[^@\s]+@[^@\s]+\.[^@\s]+$/

/** Field-level problems, or `null` when the form can be sent. */
export function feedbackProblems(email: string, message: string): { email?: string; message?: string } | null {
  const problems: { email?: string; message?: string } = {}
  if (!EMAIL_SHAPE.test(email.trim())) problems.email = "Enter an email address we can reply to."
  const text = message.trim()
  if (!text) problems.message = "Tell us what you need help with."
  else if (text.length > FEEDBACK_MAX_LENGTH) problems.message = `Keep it under ${FEEDBACK_MAX_LENGTH} characters.`
  return Object.keys(problems).length ? problems : null
}

/**
 * Help and feedback form opened from the profile menu. It posts to the same
 * `/api/contact` endpoint as the marketing site, so the message reaches the
 * team inbox without the teacher leaving the app or needing a mail client.
 * The email is prefilled from the profile and stays editable.
 */
export function HelpFeedbackDialog({
  open,
  onClose,
  defaultEmail,
}: {
  open: boolean
  onClose: () => void
  defaultEmail: string
}) {
  const { toast } = useToast()
  const [email, setEmail] = useState(defaultEmail)
  const [message, setMessage] = useState("")
  const [problems, setProblems] = useState<{ email?: string; message?: string } | null>(null)
  const [sending, setSending] = useState(false)
  const [failure, setFailure] = useState<string | null>(null)

  function close() {
    if (sending) return
    setFailure(null)
    setProblems(null)
    onClose()
  }

  async function submit(event: FormEvent) {
    event.preventDefault()
    const found = feedbackProblems(email, message)
    setProblems(found)
    if (found) return
    setSending(true)
    setFailure(null)
    try {
      await sendContactMessage(email.trim(), message.trim())
      setMessage("")
      toast({ title: "Message sent", description: "Thanks. We will reply by email.", variant: "success" })
      onClose()
    } catch (error) {
      setFailure(contactFailureCopy(error))
    } finally {
      setSending(false)
    }
  }

  return (
    <Modal
      open={open}
      onClose={close}
      title="Help and feedback"
      description="Ask a question or tell us what to improve. A person on the Lemely team reads every message."
      footer={
        <>
          <Button type="button" variant="ghost" onClick={close} disabled={sending}>
            Cancel
          </Button>
          <Button type="submit" variant="primary" form="help-feedback-form" loading={sending}>
            Send message
          </Button>
        </>
      }
    >
      <form id="help-feedback-form" onSubmit={submit} noValidate className="grid gap-4">
        <Input
          label="Your email"
          type="email"
          autoComplete="email"
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          error={problems?.email}
        />
        <Textarea
          label="Message"
          rows={5}
          maxLength={FEEDBACK_MAX_LENGTH}
          value={message}
          onChange={(e) => setMessage(e.target.value)}
          error={problems?.message}
        />
        {failure ? (
          <p role="alert" className="text-body-sm text-error">
            {failure}
          </p>
        ) : null}
      </form>
    </Modal>
  )
}
