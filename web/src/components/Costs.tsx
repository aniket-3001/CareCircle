import { Check, HandCoins, Receipt, Scale, X } from 'lucide-react';
import { useMemo, useState } from 'react';
import type { LedgerItem, Transfer } from '../api/types';
import { Async } from './Async';
import { Pill, Spinner } from './Pill';
import { useToast } from './Toast';
import { nameOf } from '../lib/format';
import { useApp, useLoad } from '../state';
import { tr } from '../lib/i18n';

/** Paise -> "₹2,400.00". Money is whole paise everywhere; it only becomes rupees to show it or to read it from a field. */
const rupees = (paise: number): string => new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR' }).format(paise / 100);
const toPaise = (r: string): number => Math.round(Number(r) * 100);

/**
 * The circle's shared costs: who paid for what, how it splits, what everyone owes, and the fewest transfers that make
 * them square. Every cost and settle-up payment is pending until a second carer approves it — nobody approves their own.
 */
export function Costs(): React.JSX.Element {
  const app = useApp();
  const toast = useToast();
  const led = useLoad((a) => a.api.ledger(), [app.rev]);
  const you = led.data?.you ?? '';
  const members = useMemo(() => led.data?.members ?? [], [led.data]);

  const [desc, setDesc] = useState('');
  const [amount, setAmount] = useState('');
  const [paidBy, setPaidBy] = useState('');
  const [uneven, setUneven] = useState(false);
  const [weights, setWeights] = useState<Record<string, number>>({});
  const [busy, setBusy] = useState(false);

  const payer = paidBy || you || members[0] || '';
  const shares = uneven ? Object.fromEntries(members.map((m) => [m, Math.max(1, Math.round(weights[m] ?? 1))])) : undefined;

  async function addCost(e: React.FormEvent): Promise<void> {
    e.preventDefault();
    const paise = toPaise(amount);
    if (!(paise > 0)) { toast('Enter an amount above zero'); return; }
    setBusy(true);
    try {
      await app.api.costAdd(desc.trim() || 'Expense', paise, payer, shares);
      setDesc(''); setAmount(''); setUneven(false); setWeights({});
      toast('Cost added — waiting for another carer to approve it');
      app.bump();
    } catch (err) { toast(err instanceof Error ? err.message : 'Could not save'); } finally { setBusy(false); }
  }
  const act = async (make: () => Promise<unknown>, ok: string): Promise<void> => {
    try { await make(); toast(ok); app.bump(); } catch (err) { toast(err instanceof Error ? err.message : 'Could not save'); }
  };
  async function recordTransfer(t: Transfer): Promise<void> {
    await act(() => app.api.paymentAdd(t.frm, t.to, t.amount), 'Payment recorded — the carer who was paid confirms it');
  }

  return (
    <section className="card" aria-labelledby="costs-title" data-testid="costs">
      <div className="card-head"><h2 id="costs-title">{tr('Shared costs')}</h2><Receipt size={20} aria-hidden="true" /></div>
      <p className="muted small">{tr('What caring costs, split between the carers. Nothing counts until another carer approves it, and nobody approves their own.')}</p>

      <Async state={led}>
        {(l) => (
          <div className="stack">
            {/* balances */}
            <div className="rows" data-testid="balances">
              {l.balances.map((b) => {
                const net = b.net;
                const tone = net > 0 ? 'ok' : net < 0 ? 'warn' : 'mute';
                const word = net > 0 ? tr('is owed') : net < 0 ? tr('owes') : tr('is square');
                return (
                  <div key={b.member} className="item">
                    <div className="item__title">{nameOf(b.member)}{b.member === you ? ` (${tr('you')})` : ''}</div>
                    <div className="row"><Pill tone={tone}>{word}{net !== 0 ? ` ${rupees(Math.abs(net))}` : ''}</Pill></div>
                  </div>
                );
              })}
            </div>

            {/* settle up */}
            <div className="stack">
              <div className="row"><Scale size={18} aria-hidden="true" /><h3 style={{ margin: 0 }}>{tr('To settle up')}</h3></div>
              {l.settle.length === 0 ? <p className="muted">{tr('Everyone is square.')}</p> : (
                <div className="rows">
                  {l.settle.map((t, i) => (
                    <div key={i} className="item" data-testid="transfer">
                      <div className="item__title">{nameOf(t.frm)} → {nameOf(t.to)}</div>
                      <div className="row">
                        <span className="num">{rupees(t.amount)}</span>
                        <button type="button" className="btn btn--soft btn--sm" onClick={() => void recordTransfer(t)}><HandCoins size={15} aria-hidden="true" /> {tr('Record this payment')}</button>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>

            {/* pending approvals */}
            {l.pending.length > 0 && (
              <div className="stack" data-testid="pending">
                <h3 style={{ margin: 0 }}>{tr('Waiting for a second carer')}</h3>
                {l.pending.map((it) => <PendingRow key={it.id} it={it} you={you} onApprove={(make, ok) => void act(make, ok)} /> )}
              </div>
            )}

            {/* add a cost */}
            <form className="grid-2" onSubmit={addCost} data-testid="add-cost">
              <label className="field">{tr('What it was for')}<input type="text" value={desc} onChange={(e) => setDesc(e.target.value)} placeholder={tr('e.g. Lab tests')} maxLength={80} required /></label>
              <label className="field">{tr('Amount in rupees')}<input type="number" inputMode="decimal" min="0" step="0.01" value={amount} onChange={(e) => setAmount(e.target.value)} placeholder={tr('e.g. 2400')} required /></label>
              <label className="field">{tr('Who paid')}
                <select value={payer} onChange={(e) => setPaidBy(e.target.value)}>{members.map((m) => <option key={m} value={m}>{nameOf(m)}{m === you ? ` (${tr('you')})` : ''}</option>)}</select>
              </label>
              <label className="field checkline"><input type="checkbox" checked={uneven} onChange={(e) => setUneven(e.target.checked)} /> {tr('One carer pays a bigger share')}</label>
              {uneven && (
                <div className="rows" style={{ gridColumn: '1 / -1' }}>
                  {members.map((m) => (
                    <label key={m} className="item">
                      <span className="item__title">{nameOf(m)}</span>
                      <input type="number" min="1" step="1" style={{ width: 72 }} value={weights[m] ?? 1} onChange={(e) => setWeights({ ...weights, [m]: Number(e.target.value) })} aria-label={`${tr('Share for')} ${nameOf(m)}`} />
                    </label>
                  ))}
                </div>
              )}
              <div className="row" style={{ gridColumn: '1 / -1' }}><button type="submit" className="btn btn--sm" disabled={busy || !amount.trim()}>{tr('Add cost')}</button>{busy && <Spinner />}</div>
            </form>

            {/* history */}
            {l.history.length > 0 && (
              <details className="stack">
                <summary className="muted">{tr('History')}</summary>
                <div className="rows">
                  {l.history.slice(0, 30).map((it) => (
                    <div key={it.id} className="item">
                      <div>
                        <div className="item__title">{it.kind === 'expense' ? it.desc : `${nameOf(it.frm)} → ${nameOf(it.to)}`}</div>
                        <div className="item__sub">{it.kind === 'expense' ? `${rupees(it.amount)} · ${tr('paid by')} ${nameOf(it.paid_by)}` : `${rupees(it.amount)} · ${tr('settle-up')}`}{it.approved_by ? ` · ${tr('approved by')} ${nameOf(it.approved_by)}` : ''}</div>
                      </div>
                    </div>
                  ))}
                </div>
              </details>
            )}
            <p className="muted small">{tr('Amounts are what the family entered. Nothing here is advice, and nothing here moves money.')}</p>
          </div>
        )}
      </Async>
    </section>
  );
}

/** One pending cost or payment. You can approve it only if you did not raise it — the gate is also enforced on the server. */
function PendingRow({ it, you, onApprove }: { it: LedgerItem; you: string; onApprove: (make: () => Promise<unknown>, ok: string) => void }): React.JSX.Element {
  const app = useApp();
  const yours = it.kind === 'expense' ? it.paid_by === you : it.frm === you;        // an expense you paid, or a payment you sent
  const label = it.kind === 'expense' ? `${it.desc} · ${rupees(it.amount)} · ${tr('paid by')} ${nameOf(it.paid_by)}` : `${nameOf(it.frm)} → ${nameOf(it.to)} · ${rupees(it.amount)}`;
  const approve = (): Promise<unknown> => (it.kind === 'expense' ? app.api.costApprove(it.id) : app.api.paymentApprove(it.id));
  return (
    <div className="item" data-testid="pending-row">
      <div>
        <div className="item__title">{label} <Pill tone="minor">{tr('pending')}</Pill></div>
        {it.kind === 'expense' && it.owed && <div className="item__sub">{Object.entries(it.owed).map(([m, v]) => `${nameOf(m)} ${rupees(v)}`).join(' · ')}</div>}
      </div>
      <div className="row">
        {yours ? <span className="muted small">{tr('Needs another carer')}</span> : (
          <>
            <button type="button" className="btn btn--sm" onClick={() => onApprove(approve, 'Approved')}><Check size={15} aria-hidden="true" /> {tr('Approve')}</button>
            {it.kind === 'expense' && <button type="button" className="icon-btn" aria-label={`${tr('Reject')} ${it.desc}`} onClick={() => onApprove(() => app.api.costReject(it.id), 'Rejected')}><X size={15} aria-hidden="true" /></button>}
          </>
        )}
      </div>
    </div>
  );
}
