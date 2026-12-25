# OfficeFlow User Guide

This guide covers day-to-day employee workflows in the OfficeFlow Web Portal and Telegram Mini App.

## 1. Signing In, Language & Account Settings
- **Sign in / Sign up**: Open the Web Portal (`http://localhost:5173` in local Compose) and sign in with your corporate credentials or accept an invitation link.
- **Language**: Switch between **English (`EN`)** and **Ukrainian (`UK`)** in the top bar or in **Settings → Profile**. Your language preference applies to the UI, e-mails, notifications, and Telegram replies.
- **Theme**: Toggle **Light** or **Dark** theme in the header.
- **Password & Recovery**: Change your password in **Settings → Security**, or use **Forgot password** on the sign-in screen to request a time-limited reset link.

## 2. Dashboard
The home dashboard summarizes your live operational state: upcoming events, today's bookings, open food sessions, pending approval queues (for managers and approvers), and recent notifications.

## 3. Events & Universal Event Builder
- **Browse & RSVP**: Open **Events** to view organization and department events. Click an event to RSVP (`Accepted`, `Tentative`, `Declined`) or join the waitlist when capacity is full.
- **Create an Event**: Click **New Event**. Simple meetings require only title, date/time, and location mode (`Online`, `Onsite`, `Hybrid`). Advanced capabilities (agenda sessions, capacity, waitlist, linked room booking, catering session, financial budget) are revealed progressively when toggled.
- **Recurring Series**: Create repeating meetings under **Events → Series**; editing a single occurrence marks it as an exception without altering the rest of the series.
- **Check-in & Calendar Export**: Organizers can generate time-limited **QR check-in codes** on the **Attendance** tab (with manual check-in always available as an accessible fallback). Any participant can export an event as an `.ics` file from the event detail page.

## 4. Booking & Resource Management
- **Interactive Office Map & List View**: Open **Resources → Office Map** to browse floors, inspect live availability markers, and reserve desks, meeting rooms, parking spaces, or equipment. Switch to the **List View** at any time for keyboard/screen-reader table booking.
- **Approvals & Priority**: Restricted rooms requiring approval enter `PENDING_APPROVAL` until an office manager or admin approves them.
- **Waitlist & Check-in**: If a slot is occupied, join the waitlist to be automatically promoted if the booking is cancelled or released as a no-show.

## 5. Food & Corporate Catering
- **Ordering**: Open **Food** to join an open group lunch or catering session before the deadline. Select items from the vendor or corporate canteen menu, review allergen badges, and add per-line dietary notes.
- **Subsidies & Splits**: For `MIXED` sessions, OfficeFlow displays your company allowance and personal portion automatically. Menu price changes after you order never alter historical order totals.

## 6. Finance & Expense Requests
- **Submit Requests**: Open **Finance → New Request**, select a category (and optional cost center, project, or linked event), enter the estimated amount, and submit for multi-stage approval.
- **Track Status**: Follow request status (`DRAFT` → `PENDING_APPROVAL` → `PARTIALLY_APPROVED` → `APPROVED` → `COMPLETED`), recorded expenses, refunds/adjustments, invoices, and payout reconciliation.

## 7. AI Assistant & Knowledge Base
- **Ask Grounded Questions**: Open **AI Assistant** to ask questions about uploaded company policies; answers include verifiable document citations or honestly abstain when no authorized evidence exists. Treat policy answers as advisory (see [release-readiness.md](release-readiness.md)).
- **Plan Actions Safely**: Ask the assistant in English or Ukrainian to draft an event or book a room. The assistant clarifies missing fields, displays a structured preview of proposed backend actions, and waits for your explicit **Confirm** click before calling any write API.
- **Offline Resilience**: If the AI model is offline, all core business modules (Events, Booking, Food, Finance) continue working normally.

## 8. Telegram Bot & Mini App
Link your Telegram account in **Settings → Telegram** using a short-lived link code. From Telegram, you can view upcoming events, RSVP, book or cancel rooms, check Food/Finance overviews, act on approvals, and ask the AI assistant using the same permissions as the Web Portal.
