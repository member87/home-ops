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
# - a Monzo payment to or from Trading 212 and the Stocks ISA deposit or withdrawal Sure's
#   Trading 212 connector imported with the opposite amount within 4 days (the closest),
#   unless the bridge filed that payment under the Cash ISA. Found here rather than taken
#   from Sure's suggestions, which can hand the deposit to an unrelated payment;
# - a Monzo payment to American Express and the "PAYMENT RECEIVED" on a credit card account
#   (the bridge's GetBankFeed rows, or an imported Amex statement) with the opposite amount
#   within 4 days (the closest). Sure files the pair as a credit card payment, so it is no
#   longer spending.
# Everything else stays a suggestion, a confirmed transfer is never touched, and a pair
# the owner rejected is never linked.

TAG = "Monzo transfer"
MIRROR = /:(pot|t212)\z/
TRADING212 = /trading ?(212|twoonetwo)/i
AMEX_PAYMENT = /american exp/i
AMEX_RECEIVED = /payment received/i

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

  linked = Transfer.confirmed.pluck(:inflow_transaction_id, :outflow_transaction_id).flatten.to_set
  deposits = entries.where("entries.external_id LIKE 'trading212_transaction_%'").reject { |e| linked.include?(e.entryable_id) }
  entries.where(source: "monzo").where("entries.external_id NOT LIKE '%:%'").order(:date).each do |monzo|
    next unless monzo.name.to_s.match?(TRADING212) && !linked.include?(monzo.entryable_id)
    next if entries.exists?(source: "monzo", external_id: "#{monzo.external_id}:t212")

    stocks = deposits.select { |e| e.amount == -monzo.amount && (e.date - monzo.date).abs <= 4 }
                     .min_by { |e| (e.date - monzo.date).abs }
    next unless stocks && link!(monzo, stocks)

    deposits.delete(stocks)
    counts[:stocks_isa] += 1
  end

  linked = Transfer.confirmed.pluck(:inflow_transaction_id, :outflow_transaction_id).flatten.to_set
  received = entries.where(accounts: { accountable_type: "CreditCard" }).where("entries.amount < 0")
                    .select { |e| e.name.to_s.match?(AMEX_RECEIVED) && !linked.include?(e.entryable_id) }
  entries.where(source: "monzo").where("entries.amount > 0").where("entries.external_id NOT LIKE '%:%'").order(:date).each do |monzo|
    next unless monzo.name.to_s.match?(AMEX_PAYMENT) && !linked.include?(monzo.entryable_id)

    card = received.select { |e| e.amount == -monzo.amount && (e.date - monzo.date).abs <= 4 }
                   .min_by { |e| (e.date - monzo.date).abs }
    next unless card && link!(monzo, card)

    received.delete(card)
    counts[:amex] += 1
  end

  puts "#{family.id}: confirmed #{counts.to_h}"
end
