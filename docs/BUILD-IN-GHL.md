# Build the four workflows in GoHighLevel

Generated from `config/flows.yaml` by `python -m kit.guide`. Edit the YAML, not this page.

GoHighLevel has no import for workflow files, so they are built once by hand and then shared as a **snapshot**
(Agency view, Account Snapshots, Create New Snapshot). After that, every new coach gets them by loading the snapshot.

## Before you start
1. Run the service at an https address and set `KIT_SECRET`.
2. Add two contact text fields with the keys `rk_claim` and `rk_text`, and the tag `human-takeover`.
3. The **Custom Webhook** action is a premium workflow action, so make sure it is switched on for the account.

## The pattern used for every text
Build it once, then copy it.

1. **Custom Webhook**: POST `https://YOUR-SERVICE/guard` with header `X-Kit-Secret`, and this body:
   ```json
   {"contact_id": "{{contact.id}}", "step": "THE STEP KEY", "appointment_start": "{{appointment.start_time}}"}
   ```
   Leave out `appointment_start` in the three workflows without an appointment. Turn on **Save response**.
2. **If / Else** on the saved response:
   - `send` is `yes`: go to step 3
   - `send` is `wait`: **Wait** 1 hour, then **Go To** step 1
   - None: end this branch. The reason is in the kit's log. If the request failed, it lands here too, and the kit lists the text as missed.
3. **Update Contact Field**: `rk_text` = response `text`, `rk_claim` = response `claim`
4. **Send SMS**: `{{contact.rk_text}}`
5. **Custom Webhook**: POST `https://YOUR-SERVICE/guard/sent` with body `{"claim": "{{contact.rk_claim}}"}`

Field names in the pickers can differ a little between accounts. Send one test contact through and check the workflow's execution log.

## Settings for all four
- **No trigger.** The kit adds and removes contacts, so two triggers can't disagree.
- **Allow re-entry**: on. A moved appointment leaves and enters again, which is what moves the reminders.


## RK 1 - Not booked
An application arrives and the person has no upcoming appointment.

| Wait | Step key | Text the kit returns |
|---|---|---|
| 15 minutes after entering | `nb_1` | Hi {first_name}, thanks for applying! You haven't picked a time yet. Grab one here: {booking_link} |
| 24 hours after entering | `nb_2` | Hi {first_name}, there are still a few times open this week: {booking_link} |
| 3 days after entering | `nb_3` | Last note from me, {first_name}. If now isn't right, no problem. If it is: {booking_link} |

## RK 2 - Confirmed
An appointment is booked or moved to a new time.

| Wait | Step key | Text the kit returns |
|---|---|---|
| right away | `cf_now` | You're booked, {first_name}: {appointment_time}. Reply here if anything changes. |
| 24 hours before the call | `cf_24h` | Reminder: we talk tomorrow, {appointment_time}. |
| 1 hour before the call | `cf_1h` | See you in an hour, {first_name}: {appointment_time}. |

For "before the call" steps, use **Wait until event start time**. If that moment has already passed, choose to skip the step.

## RK 3 - Cancelled
The appointment is cancelled and there is no other one.

| Wait | Step key | Text the kit returns |
|---|---|---|
| 10 minutes after entering | `ca_1` | Your call is cancelled, {first_name}. Want another time? {booking_link} |
| 2 days after entering | `ca_2` | Hi {first_name}, happy to find you a new time whenever it suits: {booking_link} |

## RK 4 - No-show
The appointment is marked as a no-show and there is no other one.

| Wait | Step key | Text the kit returns |
|---|---|---|
| 15 minutes after entering | `ns_1` | We missed you today, {first_name}. Shall we find another time? {booking_link} |
| 24 hours after entering | `ns_2` | Still want to talk, {first_name}? Here are the open times: {booking_link} |

## Texting hours
The guard answers `wait` outside 08:00 to 21:00 in the coach's timezone.
