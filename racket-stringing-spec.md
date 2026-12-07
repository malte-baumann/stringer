# Manage badminton racket restringing from intake to pickup

## Problem Statement

As the club's stringer, I use Excel to record whose racket I strung, when I did the work, what I charged, and what I spent on strings. At the club, I need a quick way to record a racket when someone hands it to me, identify it later among similar rackets, and see which racket to string next. I also need a simple way to tell owners when their racket is ready and see my total spending on string purchases.

## Solution

Use a phone-friendly web app with a private workspace for the stringer. At handover, save one job per racket and write the job number on a removable tag. The queue puts priority jobs first and preserves receipt order within each group. Mark a racket ready when the work is done and returned when the owner collects it.

Each job has a QR code and a shareable link. Owners can check the status in their browser and request one pickup email. Adult prices depend on the string, while kids default to €15. Each job keeps the recorded charge. The purchases view shows total spending across all time, the current year, or the current month.

## User Stories

1. As the stringer, I want to sign in on my phone, so that I can manage rackets at the club.
2. As the stringer, I want to add a job as soon as I receive a racket, so that I have a record while the owner is still there.
3. As the stringer, I want to record a new owner's first and last names separately, so that I can identify them and share only their first name on the status page.
4. As the stringer, I want suggestions for returning owners as I type, so that I can reuse an existing name.
5. As the stringer, I want the private view to show full names, so that I can distinguish people who share a first name.
6. As the stringer, I want a separate job for each racket from the same owner, so that each racket has its own instructions, status, and charge.
7. As the stringer, I want an automatically assigned job number, so that I can write it on a removable tag at handover.
8. As the stringer, I want to see the tag number next to the owner in the queue, so that I can match the physical racket to its job.
9. As the stringer, I want to enter the string and tension when known, so that I can follow the owner's instructions.
10. As the stringer, I want to save a job with the string or tension still blank and fill in the details later, so that I can record the racket at handover.
11. As the stringer, I want each job to record when I received the racket, so that I can work through the queue in receipt order.
12. As the stringer, I want to mark a job as priority, so that I can move it ahead when needed.
13. As the stringer, I want the oldest received job first within each priority group, so that I know which racket to work on next.
14. As the stringer, I want to mark a finished job ready for pickup, so that I can see which rackets still need stringing.
15. As the stringer, I want to see whose rackets are ready for pickup, so that I know which finished rackets I am still holding.
16. As the stringer, I want to mark a collected racket returned, so that it leaves my active jobs and stays in my history.
17. As a racket owner, I want to scan the QR code on the stringer's phone, so that I can open my racket's status page at handover.
18. As the stringer, I want to copy a job's link, so that I can share it later if the owner missed the scan or someone else dropped off the racket.
19. As a racket owner, I want an individual browser link for each racket, so that I can check the right racket without signing in.
20. As a racket owner, I want the page to show only my first name and the status, so that those are the only job details visible to anyone I share the link with.
21. As a racket owner, I want to enter an email address while my racket is still waiting, so that I get one message when it's ready for pickup.
22. As a racket owner, I want a link opened after stringing to show that my racket is ready immediately, so that I can arrange pickup without signing up for a message.
23. As the stringer, I want the owner link to expire when I mark the racket returned, so that the completed job is no longer visible through the link.
24. As the stringer, I want to complete a job even if nobody scans the code, so that the notification option never holds up the work.
25. As the stringer, I want the adult charge to come from the selected string, so that I can quote the correct price quickly.
26. As the stringer, I want a kids' price toggle that sets the default charge to €15 for any string, so that I can apply the club's kids' price consistently.
27. As the stringer, I want to override the suggested charge, so that I can record the amount I actually charged.
28. As the stringer, I want to edit adult string prices from my phone, so that new jobs use current prices.
29. As the stringer, I want saved charges to survive changes to the price list, so that I can trust the job history.
30. As the stringer, I want to enter the date and total paid for each purchase, so that one purchase can cover several strings.
31. As the stringer, I want to add a note to a purchase when useful, so that I can remember what it covered.
32. As the stringer, I want to see all-time spending by default, so that I can see what I have spent since starting to use the app.
33. As the stringer, I want current-year and current-month filters, so that I can see the totals and purchases for either period.
34. As the stringer, I want to keep my old Excel records as an archive, so that I can start using the app without a historical import.

## Implementation Decisions

- Both views run in a phone browser and rely on an internet connection. Only the signed-in stringer can access the private workspace or change jobs, prices, and purchases.
- Each job represents one physical racket. It has a unique, automatically assigned job number, a receipt timestamp, an owner, optional string and tension, a priority mark, a status, and its charge. The job number shown in the private workspace is the number written on the tag.
- Keep the lifecycle to **Received**, **Ready for pickup**, and **Returned**. The work queue contains **Received** jobs, sorted by priority first, then oldest receipt first within each group. Missing string or tension does not change queue position. Finished rackets awaiting collection are visible separately from the work queue.
- Use a distinct, unguessable owner link per job. The QR code displayed on the stringer's phone and the **Copy link** action use that same link. The owner page requires no account. Its only visible job details are first name and status. Access ends when the job is marked **Returned**.
- Let the owner enter a notification email only while the job is **Received**. The transition to **Ready for pickup** triggers one notification for a subscribed job. Repeated saves or retries of that transition should not send additional notifications.
- The stringer's price list maps each string to an adult price in EUR. The kids' toggle uses a flat €15 default independent of the selected string. An adult job can be recorded before its string and suggested price are known. Allow an explicit charge override and persist the job's charge independently of the current price list.
- A purchase stores the date, one EUR amount paid, and an optional note. The list and spending total use the same filter. All time is the default, with **This year** and **This month** based on the purchase date and the local calendar.

## Testing Decisions

- Proposed primary test entry point is the phone browser. Exercise the private workspace and owner page through their normal routes. Capture email at the delivery boundary so the test can assert what was sent and when. If the project already has equivalent browser and email test support, reuse it.
- Test handover with multiple rackets for one owner, unique tag numbers, a returning owner, and a job whose string or tension is missing. Confirm what the stringer sees when mixed-priority jobs are ordered, finished, and returned.
- Open two job links without signing in and confirm they show their respective first names and statuses without revealing other job details. Verify the signup flow sends one email on readiness, a late visitor sees the ready status immediately, and marking the job returned invalidates its link. Verify the private workspace requires sign-in.
- Verify adult prices differ by string, the kids' default stays €15 across strings, an override persists, and edits to prices leave earlier charges intact.
- Verify the purchase list and spending total for all three filters using purchases on both sides of month and year boundaries.
- Assertions should cover behavior the stringer or owner can observe. The destination repo has not been confirmed, so project-specific test conventions and prior examples are pending.

## Out of Scope

- Importing historical jobs or purchases from Excel.
- Pickup dates, a separate waiting status for incomplete instructions, and automatic priority based on a deadline.
- Printed QR labels and offline operation.
- String inventory, purchase line items, and allocating string costs to jobs.

## Further Notes

- Keep Excel as the historical archive. Any rackets already in hand at launch can be entered as active jobs.
- The workflow is agreed. The issue tracker destination and the project's `ready-for-agent` triage configuration still need confirmation.
