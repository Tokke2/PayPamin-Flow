# PayPamin Flow

Lokal faktura- och påminnelseapp för Windows, macOS och Linux.
Granska PDF-underlag och mejlutkast innan du skickar något.

**Bilagesidor i originalfakturor:** Vid **Importera originalfaktura till vald** eller komplettering av reskontrans fakturakopior kan du ta bort bilagesidor ur den importerade kopian. Källfilen lämnas orörd; kopian sparas i företagets `import/originalkopior/`. **Kom ihåg bilagesidorna** ger förslag på identiskt sidinnehåll nästa gång. Bekräftelse krävs alltid och inlärning sker först när fakturan sparas.

## Start och uppdatering

Installera Python-beroenden med `pip install -r requirements.txt`.
Starta med plattformens `start_paypamin_flow`-fil.
Uppdatera via **Hjälp → Sök efter uppdateringar**.
Uppdateringen ersätter programfiler, inte lokala fakturor, kontakter eller inställningar.
Avsändare, betalningsuppgifter och eventuell BCC anges lokalt i **Inställningar**.
Tidigare hårdkodade uppgifter följer inte med; kontrollera uppgifterna före nästa påminnelse.

**Exportera reskontra** skapar som standard en PDF och öppnar den efteråt.
Visar namn, fakturabelopp, kvar att betala, förfallodatum, dagar förfallen och P1/P2 skickad.

**Företagsprofiler…** i huvudfönstret eller Arkiv skapar separata företag med egna importmappar, reskontror och inställningar. Befintliga data ligger kvar i det första företaget. Bara det aktiva företagets importmapp bevakas. Byte startar om appen i systemfältet; öppna dialoger och jobb måste avslutas först.

## Stöd utvecklingen

Donationsmenyn finns under **Hjälp → Stöd PayPamin Flow**. Helt frivilligt.
- Swish: **0721-817 177**
- [PayPal](https://paypal.me/Rickard3dPrint)
- [Ko-fi](https://ko-fi.com/tokke2)

Se [LICENSE](LICENSE) för användningsvillkor och [CHANGELOG.md](CHANGELOG.md) för historik.
