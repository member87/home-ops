# Confirms the transfers whose two legs are certain, so moving money between the owner's
# own accounts leaves income and spending. Run by the sure-transfers CronJob with
# `bin/rails runner`: Sure's API cannot create or confirm a transfer, and Sure leaves the
# pairs it guesses itself as unconfirmed "Match?" suggestions.
#
# Certain pairs:
# - a Monzo transaction and the mirror the bridge wrote for it on the pot or Trading 212
#   Cash ISA account (external ids tx_X and tx_X:pot / tx_X:t212);
# - two legs the bridge tagged "Monzo transfer": one payment between two of the owner's
#   Monzo accounts, each side read from its own account's feed;
# - Sure's suggestion pairing a Monzo payment to Trading 212 with a deposit or withdrawal
#   Sure's Trading 212 connector imported for the Stocks ISA, unless the bridge filed that
#   payment under the Cash ISA.
# Everything else stays a suggestion, a confirmed transfer is never touched, and a pair
# the owner rejected is never linked.

TAG = "Monzo transfer"
MIRROR = /:(pot|t212)\z/
TRADING212 = /trading ?(212|twoonetwo)/i

# Confirmed transfer between two entries of opposite amounts; Sure's other guesses that
# involve either leg are dropped. Returns true when it linked them.
def link!(first, second)
  inflow, outflow = first.amount.negative? ? [first, second] : [second, first]
  return false unless inflow.amount.negative? && inflow.amount == -outflow.amount
  return false if inflow.account_id == outflow.account_id

  legs = [inflow.entryable_id, outflow.entryable_id]
  existing = Transfer.where(inflow_transaction_id: legs).or(Transfer.where(outflow_transaction_id: legs)).to_a
  return false if existing.any?(&:confirmed?)
  return false if RejectedTransfer.exists?(inflow_transaction_id: inflow.entryable_id, outflow_transaction_id: outflow.entryable_id)

  Transfer.transaction do
    exact = existing.find { |t| t.inflow_transaction_id == inflow.entryable_id && t.outflow_transaction_id == outflow.entryable_id }
    (existing - [exact]).each(&:destroy!)
    transfer = exact || Transfer.create!(inflow_transaction_id: inflow.entryable_id, outflow_transaction_id: outflow.entryable_id, status: "pending")
    transfer.confirm!
  end
  true
rescue ActiveRecord::RecordInvalid, ActiveRecord::RecordNotFound => e
  puts "skipped #{first.external_id} <-> #{second.external_id}: #{e.message}"
  false
end

Family.find_each do |family|
  entries = Entry.joins(:account).where(accounts: { family_id: family.id }, entryable_type: "Transaction")
  counts = Hash.new(0)

  entries.where(source: "monzo").where("entries.external_id ~ ':(pot|t212)$'").find_each do |mirror|
    base = entries.find_by(source: "monzo", external_id: mirror.external_id.sub(MIRROR, ""))
    counts[:mirror] += 1 if base && link!(base, mirror)
  end

  if (tag = family.tags.find_by(name: TAG))
    tagged = entries.where(entryable_id: Tagging.where(tag_id: tag.id, taggable_type: "Transaction").select(:taggable_id)).order(:date).to_a
    outflows, inflows = tagged.partition { |e| e.amount.positive? }
    outflows.each do |out|
      match = inflows.find { |inn| inn.account_id != out.account_id && inn.amount == -out.amount && (inn.date - out.date).abs <= 1 }
      next unless match

      inflows.delete(match)
      counts[:monzo] += 1 if link!(out, match)
    end
  end

  Transfer.pending.includes(inflow_transaction: :entry, outflow_transaction: :entry).find_each do |transfer|
    legs = [transfer.inflow_transaction.entry, transfer.outflow_transaction.entry]
    monzo = legs.find { |e| e.source == "monzo" && e.name.to_s.match?(TRADING212) }
    stocks = legs.find { |e| e.external_id.to_s.start_with?("trading212_transaction_") }
    next unless monzo && stocks && monzo.account.family_id == family.id
    next if entries.exists?(source: "monzo", external_id: "#{monzo.external_id}:t212")

    counts[:stocks_isa] += 1 if link!(monzo, stocks)
  end

  puts "#{family.id}: confirmed #{counts.to_h}"
end
