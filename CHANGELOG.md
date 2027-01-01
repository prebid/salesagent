# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [4.0.0](https://github.com/prebid/salesagent/compare/v3.1.0...v4.0.0) (2027-01-01)


### ⚠ BREAKING CHANGES

* **get_products:** on a require_brand tenant, get_products without credentials now answers AUTH_MISSING. It used to return products when the request named a brand, and PERMISSION_DENIED when it did not.
* first-run setup moves out of the serving app into CLI commands and a compose demo profile
* move first-run setup to CLI commands and compose demo profile ([#2628](https://github.com/prebid/salesagent/issues/2628))
* a request that carries Signature or Signature-Input, with or without a bearer, is no longer routed by x-adcp-tenant. A buyer that signs and names the tenant by that header on a host serving no tenant now gets TENANT_UNDEFINED (421, terminal). Migration: send the request to the tenant's own host, its virtual_host (Custom Domain in the Admin UI), and sign for that origin.
* a tenant with no saved advertising policy serves no products. Operators must save a policy on the Policy page for every tenant before upgrading; "accept briefs without checking" is the smallest one. A tenant that turns checks on must also configure an AI provider of its own.

### Features

* **ci:** add BDD coverage scoreboard generator ([#2720](https://github.com/prebid/salesagent/issues/2720)) ([e10b7b0](https://github.com/prebid/salesagent/commit/e10b7b0f166a3621c0c9e2b2a6c9862f7b4dc7d2))
* **ci:** mark each scoreboard feature as offered or not yet built ([#2840](https://github.com/prebid/salesagent/issues/2840)) ([333b9f1](https://github.com/prebid/salesagent/commit/333b9f12ca17b5e6e627374e5b5ebcda93b87475))
* **ci:** pin storyboard grading to AdCP 3.2.14 independently of the seller SDK ([#2998](https://github.com/prebid/salesagent/issues/2998)) ([171d9b1](https://github.com/prebid/salesagent/commit/171d9b1a2c497f775a5d4b7708da43144777d18b))
* first-run setup moves out of the serving app into CLI commands and a compose demo profile ([c56aa44](https://github.com/prebid/salesagent/commit/c56aa44707cc5b2297b0df1116b2ab9e93c808ec))
* get_products answers CONFIGURATION_ERROR until the tenant saves an advertising policy ([bd23e1d](https://github.com/prebid/salesagent/commit/bd23e1d0a704e1f64d442b1cf0af6d9d5a83ba17)), refs [#2698](https://github.com/prebid/salesagent/issues/2698)
* move first-run setup to CLI commands and compose demo profile ([#2628](https://github.com/prebid/salesagent/issues/2628)) ([c56aa44](https://github.com/prebid/salesagent/commit/c56aa44707cc5b2297b0df1116b2ab9e93c808ec))
* **products:** emit brief_relevance, filter on required_policies, bind UC-001 core discovery ([#2825](https://github.com/prebid/salesagent/issues/2825)) ([d7c56f4](https://github.com/prebid/salesagent/commit/d7c56f47c1afdd60e9d1989e48974892ca7b02e3))
* resolve a signature-only request's keyid against the addressed tenant's onboarding records ([#2412](https://github.com/prebid/salesagent/issues/2412)) ([e8b927a](https://github.com/prebid/salesagent/commit/e8b927a893ea8d83d4769f931edcf8ba9459f150))


### Bug Fixes

* **a2a:** discard native tasks after each invocation ([#2468](https://github.com/prebid/salesagent/issues/2468)) ([99751ea](https://github.com/prebid/salesagent/commit/99751ea80a2876dd3bc2258b530cc909d95a1e02))
* **admin:** address review on the health probes ([3a7b222](https://github.com/prebid/salesagent/commit/3a7b222310382ee0636ad7a52f92ac516260fcb2))
* **admin:** answer a Broadstreet test connection Broadstreet refuses with the error's code line ([fe3e0a2](https://github.com/prebid/salesagent/commit/fe3e0a291acba8d8db8d204e73711d9a866071d7))
* **admin:** answer a Broadstreet test connection Broadstreet refuses with the error's code line ([512ca8e](https://github.com/prebid/salesagent/commit/512ca8e9a2120ac44620f5926341fb6074784193))
* **admin:** answer a Broadstreet test connection Broadstreet refuses with the error's code line ([#2799](https://github.com/prebid/salesagent/issues/2799)) ([fe3e0a2](https://github.com/prebid/salesagent/commit/fe3e0a291acba8d8db8d204e73711d9a866071d7))
* **admin:** check a local redirect path in one place ([#2671](https://github.com/prebid/salesagent/issues/2671)) ([2f548fd](https://github.com/prebid/salesagent/commit/2f548fd710e7e689113838865142f0ac1c55599e))
* **admin:** confirm before deactivating a tenant and correct the media buys text ([#2958](https://github.com/prebid/salesagent/issues/2958)) ([1608a0b](https://github.com/prebid/salesagent/commit/1608a0bf0d44789b5b1239cd3f745a4c46b247ad))
* **admin:** delete unused media_buy_approval.html template ([8e25473](https://github.com/prebid/salesagent/commit/8e25473069fad5cb28d6ef3643b395dace67315b))
* **admin:** delete unused media_buy_approval.html template ([9007d74](https://github.com/prebid/salesagent/commit/9007d74f0751966a1c068e6806fa85d6c1dc0835)), refs [#2687](https://github.com/prebid/salesagent/issues/2687)
* **admin:** delete unused media_buy_approval.html template ([#2792](https://github.com/prebid/salesagent/issues/2792)) ([8e25473](https://github.com/prebid/salesagent/commit/8e25473069fad5cb28d6ef3643b395dace67315b))
* **admin:** fail a sync job that stopped reporting, so a restart no longer blocks the next inventory sync [[#2754](https://github.com/prebid/salesagent/issues/2754)] ([#2952](https://github.com/prebid/salesagent/issues/2952)) ([e052fae](https://github.com/prebid/salesagent/commit/e052faeb3967b3c4778cc9a5eb18c0cec55657cf))
* **admin:** give the common-intersection format rule one typed refusal ([#2677](https://github.com/prebid/salesagent/issues/2677)) ([0bb1050](https://github.com/prebid/salesagent/commit/0bb105090353cc14a5071b74b8f662c40f7281e1))
* **admin:** give the health probes their own fixed answer, without a traceback ([c33c0dc](https://github.com/prebid/salesagent/commit/c33c0dc34eed7215e776d9046e8f9479c66ea45c))
* **admin:** give the health probes their own fixed answer, without a traceback ([23c9c3c](https://github.com/prebid/salesagent/commit/23c9c3cd52c51fab12f569e7d19941d5f7a5c222))
* **admin:** give the health probes their own fixed answer, without a traceback ([#2805](https://github.com/prebid/salesagent/issues/2805)) ([c33c0dc](https://github.com/prebid/salesagent/commit/c33c0dc34eed7215e776d9046e8f9479c66ea45c))
* **admin:** keep a health probe from extending the database fail-fast window ([ed52373](https://github.com/prebid/salesagent/commit/ed52373175c414e884616640c3658915e5234ade))
* **admin:** keep the error page's links under the admin's mount ([bc6bf5b](https://github.com/prebid/salesagent/commit/bc6bf5b172d0c6fccb73e5c72d1710f380033234))
* **admin:** keep the error page's links under the admin's mount ([a99a83b](https://github.com/prebid/salesagent/commit/a99a83b2811adf369ef7286fe52ad36874f1e88c))
* **admin:** keep the error page's links under the admin's mount ([#2807](https://github.com/prebid/salesagent/issues/2807)) ([bc6bf5b](https://github.com/prebid/salesagent/commit/bc6bf5b172d0c6fccb73e5c72d1710f380033234))
* **admin:** manage the advertising policy through the tenant management API ([7a56d31](https://github.com/prebid/salesagent/commit/7a56d31680dff7bc7373e2a0bc9fd80d7b314c9b)), refs [#2697](https://github.com/prebid/salesagent/issues/2697)
* **admin:** Policy page warns on typed-but-unsaved edits and adds top Save/Cancel ([9961abf](https://github.com/prebid/salesagent/commit/9961abfe2c194e6a124f5946d41551d041d3fc67))
* **admin:** Policy page warns on typed-but-unsaved edits and adds top Save/Cancel ([64d548e](https://github.com/prebid/salesagent/commit/64d548e2742d6b0b73a09552d2e0e41a2ec90fc0))
* **admin:** Policy page warns on typed-but-unsaved edits and adds top Save/Cancel ([#2797](https://github.com/prebid/salesagent/issues/2797)) ([9961abf](https://github.com/prebid/salesagent/commit/9961abfe2c194e6a124f5946d41551d041d3fc67))
* **admin:** preserve advertiser IDs entered during creation ([#2423](https://github.com/prebid/salesagent/issues/2423)) ([4f7a187](https://github.com/prebid/salesagent/commit/4f7a1872ecf6db2304f02efad5c84b1a07182ca6))
* **admin:** record a refused action's refusal message in its audit row ([aff7086](https://github.com/prebid/salesagent/commit/aff7086858d2e8a03a04c44551f283bbffa2a655))
* **admin:** record a refused action's refusal message in its audit row ([353251b](https://github.com/prebid/salesagent/commit/353251b4282019852a9b69191b87a136a6e225e1))
* **admin:** record a refused action's refusal message in its audit row ([#2804](https://github.com/prebid/salesagent/issues/2804)) ([aff7086](https://github.com/prebid/salesagent/commit/aff7086858d2e8a03a04c44551f283bbffa2a655))
* **admin:** redirect settings saves to registered views ([#2424](https://github.com/prebid/salesagent/issues/2424)) ([3ffb47c](https://github.com/prebid/salesagent/commit/3ffb47c550de9ae8e01b88069f889573b0d582d2))
* **admin:** refuse a blocked outbound URL with one EgressUrlRefused refusal ([#2729](https://github.com/prebid/salesagent/issues/2729)) ([7462d0a](https://github.com/prebid/salesagent/commit/7462d0a9a28e37c0b37ebf9ea5c653ee3445a2d8))
* **admin:** refuse a GAM refresh token Google rejects ([603a2cd](https://github.com/prebid/salesagent/commit/603a2cd464fdf41473f4ee13aa0cf26bba13d7c4))
* **admin:** refuse a GAM refresh token Google rejects ([ed22937](https://github.com/prebid/salesagent/commit/ed22937f6773176d4fed1b8778ca618356c9dbee))
* **admin:** refuse a GAM refresh token Google rejects ([#2791](https://github.com/prebid/salesagent/issues/2791)) ([603a2cd](https://github.com/prebid/salesagent/commit/603a2cd464fdf41473f4ee13aa0cf26bba13d7c4))
* **admin:** refuse a missing record by its class through one require() ([#2669](https://github.com/prebid/salesagent/issues/2669)) ([1de5a0f](https://github.com/prebid/salesagent/commit/1de5a0f1615eed084e9f505b226ae85bde772b76))
* **admin:** refuse an AI connection test that times out or names a non-string provider ([392dd4a](https://github.com/prebid/salesagent/commit/392dd4ac4bbac362681a06a4d755f2e7e1d9d1cf))
* **admin:** refuse an AI connection test that times out or names a non-string provider ([58f51e5](https://github.com/prebid/salesagent/commit/58f51e5a37a0a82a2c49018346a5aa0c99638216))
* **admin:** refuse an AI connection test that times out or names a non-string provider ([#2796](https://github.com/prebid/salesagent/issues/2796)) ([392dd4a](https://github.com/prebid/salesagent/commit/392dd4ac4bbac362681a06a4d755f2e7e1d9d1cf))
* **admin:** refuse an unconnected GAM tenant with one GAMNotConnected refusal ([#2728](https://github.com/prebid/salesagent/issues/2728)) ([4f0d58b](https://github.com/prebid/salesagent/commit/4f0d58b5154cbdb0313c70e1b339f71affca11b4))
* **admin:** refuse GAM reporting for a tenant that is not set up for it ([29ebd0d](https://github.com/prebid/salesagent/commit/29ebd0de077d008efd7e74b98568307394b95df7))
* **admin:** refuse GAM reporting for a tenant that is not set up for it ([8c36102](https://github.com/prebid/salesagent/commit/8c3610295449ee7af3776f5bd29fb5a129a60711))
* **admin:** refuse GAM reporting for a tenant that is not set up for it ([#2794](https://github.com/prebid/salesagent/issues/2794)) ([29ebd0d](https://github.com/prebid/salesagent/commit/29ebd0de077d008efd7e74b98568307394b95df7))
* **admin:** refuse malformed optional pricing values on the product form ([#2955](https://github.com/prebid/salesagent/issues/2955)) ([5f0a094](https://github.com/prebid/salesagent/commit/5f0a0948904b3aec602e91f299b367616b6c4887))
* **admin:** remove the setup-session branch, the default compose signing key, and restore the login next test [[#2293](https://github.com/prebid/salesagent/issues/2293)] ([#2780](https://github.com/prebid/salesagent/issues/2780)) ([1faa70b](https://github.com/prebid/salesagent/commit/1faa70b3d1a85274c12c41829f7d69d9e7e6c522))
* **admin:** send sign-in callback error pages back where the flow started ([e91f76c](https://github.com/prebid/salesagent/commit/e91f76c908bc17f9f33aa8096639f87446d65e78))
* **admin:** share safe typed error formatting ([a348fbe](https://github.com/prebid/salesagent/commit/a348fbeaf6641982c164641d0044d15f6685b7b6))
* **admin:** show the deactivation message when Google sign in is configured ([#2979](https://github.com/prebid/salesagent/issues/2979)) ([7a7d4ae](https://github.com/prebid/salesagent/commit/7a7d4aed613fb2cd539437f6532c811d5870e994))
* **admin:** the Policy page and the tenant API edit advertising_policy, and policy_settings is dropped ([#2725](https://github.com/prebid/salesagent/issues/2725)) ([182d9fa](https://github.com/prebid/salesagent/commit/182d9fa1aff994758e1b8bdcbdd01a69bcfb9473))
* **admin:** the Policy page edits advertising_policy, and policy_settings is dropped ([2d0158f](https://github.com/prebid/salesagent/commit/2d0158fc425ee0b5388d8702e81640c7b683b975)), refs [#2692](https://github.com/prebid/salesagent/issues/2692) [#2697](https://github.com/prebid/salesagent/issues/2697)
* align complexity ceilings with the merged tree ([3fb8e26](https://github.com/prebid/salesagent/commit/3fb8e26786ac4e0ac57ceb625d799220c84ebaf7))
* align persisted-value advisory details and readers ([09be94b](https://github.com/prebid/salesagent/commit/09be94ba8d21006f9332a482cbcf7822d36a1e88))
* **bdd:** grade unsupported catalog matching ([#2714](https://github.com/prebid/salesagent/issues/2714)) ([493d657](https://github.com/prebid/salesagent/commit/493d6571867a97164649db3db3c440e41066994a))
* canonicalize deployment URLs and backfill profile inventory on repair ([e8dba3c](https://github.com/prebid/salesagent/commit/e8dba3c35a89b60bce64e49b13c795f093d780f6))
* **ci:** clear the creative-agent image's open Trivy alerts ([#2831](https://github.com/prebid/salesagent/issues/2831)) ([6021a13](https://github.com/prebid/salesagent/commit/6021a13c39e7121b648a696d91c5fb1c1938781d))
* **ci:** trust the signing test kit at the storyboard runner's bearer principal ([#2880](https://github.com/prebid/salesagent/issues/2880)) ([9a6a876](https://github.com/prebid/salesagent/commit/9a6a87684b51d06e0d6299104d4bd8c9e5ce032b))
* **creatives:** bound HTML5 validation and reuse platform assets ([ccce469](https://github.com/prebid/salesagent/commit/ccce4692315287aeab30984084f80065b3e654ef))
* **creatives:** check every html5 bundle a buy names before refusing it ([9c01a12](https://github.com/prebid/salesagent/commit/9c01a1276bc3a11c12d56c600d585e050f2c59b5))
* **creatives:** point a pre-booking refusal at the first creative the request names ([235f6b7](https://github.com/prebid/salesagent/commit/235f6b7393442a93f2acbc290bfc6224923ecf95))
* **creatives:** push a creative only if it is the revision the push read ([a7abb43](https://github.com/prebid/salesagent/commit/a7abb43d9781c41bc53837f95ee66c947b280db7))
* **creatives:** refuse an html5 bundle body that is not an intact zip archive ([f38a586](https://github.com/prebid/salesagent/commit/f38a586b48e9825a96453f19003daf5e38edbef9))
* **creatives:** refuse invalid ZIP filename metadata ([4bcaf83](https://github.com/prebid/salesagent/commit/4bcaf8324bd20df5a4714c6bf27f8b5094b8f1e3))
* **db:** reconcile booked contract and signing migration heads ([3f34634](https://github.com/prebid/salesagent/commit/3f3463491dfe3dee7de406843034e7e2dcbc56cc))
* **db:** run the composite creative-assignment key after main's channel remap ([39ebe55](https://github.com/prebid/salesagent/commit/39ebe55fc9dd2a396bc3904911e2f170ef4c6a0d))
* **deps:** update filelock for security checks ([1440a7f](https://github.com/prebid/salesagent/commit/1440a7f09aad63187c4ed8556391262cdc599fce))
* derive a CPC package's delivery clicks from its own spend ([#2956](https://github.com/prebid/salesagent/issues/2956)) ([5c9dc7d](https://github.com/prebid/salesagent/commit/5c9dc7dcf64abb4a74cf7eac46968ea4e86a4225)), refs [#2394](https://github.com/prebid/salesagent/issues/2394)
* **dynamic-products:** apply max_signals after eligibility filtering ([33c00b1](https://github.com/prebid/salesagent/commit/33c00b12eb59394a0abdc700a4eaeeca297a79fd))
* **dynamic-products:** match registry agent URLs and seed targeting in BDD ([c40a8a0](https://github.com/prebid/salesagent/commit/c40a8a0d9d06417f03507ae79d43d131225584b2))
* **dynamic-products:** preserve template channels in variants ([096ffa4](https://github.com/prebid/salesagent/commit/096ffa49116a44368d95a3d3d6651282b15d462d))
* **dynamic-products:** reject variants with missing activation keys ([c7ce902](https://github.com/prebid/salesagent/commit/c7ce902197db264fc7d200f35dfa68b0f33a5699))
* **dynamic-products:** require applicable signal targeting for variants ([#2291](https://github.com/prebid/salesagent/issues/2291)) ([6b9a69a](https://github.com/prebid/salesagent/commit/6b9a69a4a4e4aa70609a8e5aae14e68b9afbc07f))
* **dynamic-products:** treat signals_agent_ids=None as all agents ([4c808c7](https://github.com/prebid/salesagent/commit/4c808c7072e459ea2ae4e449263cff88435d5913))
* **e2e:** share the ordered stack readiness gate ([#2516](https://github.com/prebid/salesagent/issues/2516)) ([1ea9fdb](https://github.com/prebid/salesagent/commit/1ea9fdb4266abe8df2fe1e079569e504d5372a4b))
* **gam:** book the product's native_style_id as the native placeholder's creative template ([#2445](https://github.com/prebid/salesagent/issues/2445)) ([f7e9959](https://github.com/prebid/salesagent/commit/f7e99594f5a035fa79156ce149e14056f6bca563))
* **gam:** build line-item targeting from the product's effective implementation config ([#2273](https://github.com/prebid/salesagent/issues/2273)) ([94e1c1e](https://github.com/prebid/salesagent/commit/94e1c1ea9e4deb02250d30e620e8f49c5dc64892))
* **gam:** report the cause when trafficker_id auto-detection fails ([#2767](https://github.com/prebid/salesagent/issues/2767)) ([4099005](https://github.com/prebid/salesagent/commit/40990059ca0470b7ba1b021af871dadf1520c908))
* **gam:** set gam_service_account_email when a service-account key is pasted ([#2271](https://github.com/prebid/salesagent/issues/2271)) ([6ba6d3b](https://github.com/prebid/salesagent/commit/6ba6d3be022fab5f932b5676b9bda85a1032bf11))
* **gam:** set the native size type on format-specific templates ([#2850](https://github.com/prebid/salesagent/issues/2850)) ([8206402](https://github.com/prebid/salesagent/commit/8206402bbed3c7b8525e0e0bda256d8aa6fbd848))
* **gam:** upload an html5 bundle as an Html5Creative ([ed6fd32](https://github.com/prebid/salesagent/commit/ed6fd32e8f953ea4acd6712727fc59ea1f7c1cf3))
* **gam:** wait and retry a GAM call refused with QuotaError.EXCEEDED_QUOTA ([#2847](https://github.com/prebid/salesagent/issues/2847)) ([c188f8c](https://github.com/prebid/salesagent/commit/c188f8c8d3a14b65e70d95d3644dafd70928a3f8)), refs [#2843](https://github.com/prebid/salesagent/issues/2843)
* **get_products:** apply filters.required_vendor_metrics ([#2960](https://github.com/prebid/salesagent/issues/2960)) ([e800938](https://github.com/prebid/salesagent/commit/e800938424356b2625df3d532ed28c5cf87c10a9))
* **get_products:** refuse a buying_mode outside the pinned enum ([#2717](https://github.com/prebid/salesagent/issues/2717)) ([114e0ac](https://github.com/prebid/salesagent/commit/114e0ac1d6beddb929f5cdf2b27b58b128f18033))
* **get_products:** refuse a companion field the buying_mode rules out ([#2718](https://github.com/prebid/salesagent/issues/2718)) ([4fa5253](https://github.com/prebid/salesagent/commit/4fa525340025c34c66a610a9d851af557c9ff019))
* **get_products:** refuse refine mode and redact anonymous pricing ([#2722](https://github.com/prebid/salesagent/issues/2722)) ([75c6633](https://github.com/prebid/salesagent/commit/75c663365574227b90dbd68f67c3cdccc1803603))
* **get_products:** require a credential under the require_brand policy ([#2947](https://github.com/prebid/salesagent/issues/2947)) ([766301b](https://github.com/prebid/salesagent/commit/766301b5a91fdf0ca99cd33bf4d3d48b9bbde4a1))
* **harness:** share publisher origin registration across environments ([2646cf6](https://github.com/prebid/salesagent/commit/2646cf6cace4aff3ba5faa56a66b2ca4f819c7d3))
* hold a creative assigned to a booked package to the contract it was booked on ([a27a1c6](https://github.com/prebid/salesagent/commit/a27a1c6e1ed9401599c0d754aec6281bd3112eeb))
* hold an approved or pushed package to the format contract it was booked on ([9ece7b1](https://github.com/prebid/salesagent/commit/9ece7b1004fc2d26655b4c970f31c9261573dec1))
* include signal activation key in variant booking targeting ([#2993](https://github.com/prebid/salesagent/issues/2993)) ([276827e](https://github.com/prebid/salesagent/commit/276827e8802b3a85e6833aae8fc505aa4ce8a4a7))
* isolate migration, signing and creative tests across execution orders ([#2858](https://github.com/prebid/salesagent/issues/2858)) ([14f787d](https://github.com/prebid/salesagent/commit/14f787db3180f88a745ee6a0d1d2d412791282eb))
* keep enabled when downgrading a stored advertising policy ([#2758](https://github.com/prebid/salesagent/issues/2758)) ([ded5da4](https://github.com/prebid/salesagent/commit/ded5da48ed10e209cac7641c4f8bdb63d3cd8547))
* keep update_media_buy's unit of work out of the adapters' sessions ([#2683](https://github.com/prebid/salesagent/issues/2683)) ([1a9a6fc](https://github.com/prebid/salesagent/commit/1a9a6fc2f4c931680bf5d56cd01763b4ee4b30c7))
* load adapter targeting config only for dynamic variants ([11cb934](https://github.com/prebid/salesagent/commit/11cb9341cca5d809793054c8d71c813f2fc1b3f1))
* merge the two Alembic heads on main ([#2733](https://github.com/prebid/salesagent/issues/2733)) ([fd90772](https://github.com/prebid/salesagent/commit/fd90772262e21b145c7dc176a3f0ff0b0f71d3e4))
* preserve configured Admin-host routing ([f618a76](https://github.com/prebid/salesagent/commit/f618a76ef6c5c7f7d21c88150ee4d3dc0015101b))
* **products:** check stored channels before variant repair ([afa8bbd](https://github.com/prebid/salesagent/commit/afa8bbd4134b7806c6d229ceb4562ed7fcd650d5))
* **products:** copy profile inventory into generated variants ([0ef1784](https://github.com/prebid/salesagent/commit/0ef17842ce0ba680a9828b7356982c29fcec413b))
* **products:** enforce variant ACLs, repair legacy rows, merge by product id ([#2291](https://github.com/prebid/salesagent/issues/2291)) ([6b32ae1](https://github.com/prebid/salesagent/commit/6b32ae1db9de29503c01314fd91735b8155d1e82))
* **products:** keep unbookable variants out of signal refreshes ([4959a08](https://github.com/prebid/salesagent/commit/4959a083b96d3dbe5af812a86fab58effcd69bfa))
* **products:** load template graph before session close and lock pricing repair ([#2291](https://github.com/prebid/salesagent/issues/2291)) ([aa77c64](https://github.com/prebid/salesagent/commit/aa77c6433e965d5d4d4fe96456750d59993cd6c6))
* **products:** merge main and finish dynamic variant discovery after [#2993](https://github.com/prebid/salesagent/issues/2993) ([3d44bef](https://github.com/prebid/salesagent/commit/3d44beff6abd129768aa8e2e4624cd5600b9ce17))
* **products:** return complete priced dynamic variants ([7610c3a](https://github.com/prebid/salesagent/commit/7610c3a032b001b842c608ed3cee08f8b3c9f17f))
* **products:** serve dynamic variants without detached rows ([feefb76](https://github.com/prebid/salesagent/commit/feefb76cd339e785b526d8dda6757c75af445457))
* **products:** serve dynamic variants without detached rows ([#2291](https://github.com/prebid/salesagent/issues/2291)) ([45eb185](https://github.com/prebid/salesagent/commit/45eb1850ea36f541c79f338b7babfd4ba27f1fa8))
* propagate local dynamic catalog failures ([9f1678b](https://github.com/prebid/salesagent/commit/9f1678b4d5dc0f7aa369ffbf9e9b62692ebfe5fa))
* restore persisted advisory wire recovery checks ([6371dbb](https://github.com/prebid/salesagent/commit/6371dbb5b6ed8fbe19d028f2233406910b9e51e7))
* restore signing-key factory import and reconcile migration heads ([#2781](https://github.com/prebid/salesagent/issues/2781)) ([3339361](https://github.com/prebid/salesagent/commit/3339361630931366a30598448cd0c0e4617a9b89))
* satisfy mypy for dynamic variant channels ([6650806](https://github.com/prebid/salesagent/commit/6650806bfa891afa3d3643edd1c373951cf8cea9))
* save an advertising policy on the demo tenant ([6eb5d27](https://github.com/prebid/salesagent/commit/6eb5d272b59284efbbab5cd4cb5f874a085fe78e)), refs [#2698](https://github.com/prebid/salesagent/issues/2698)
* scope the assignment package lookup to the caller's media buys ([62caca1](https://github.com/prebid/salesagent/commit/62caca18d316e08263b306e285061da0f4a259a7))
* scope the assignment package lookup to the caller's media buys ([#2443](https://github.com/prebid/salesagent/issues/2443)) ([62caca1](https://github.com/prebid/salesagent/commit/62caca18d316e08263b306e285061da0f4a259a7))
* **security:** log no part of a URL refused at ingest ([abbb99f](https://github.com/prebid/salesagent/commit/abbb99f40e117384cfd76f3dec00368e656de3df))
* **security:** log no part of a URL refused at ingest ([22eda7f](https://github.com/prebid/salesagent/commit/22eda7f768004ea89a907fd7f9507c9495884ee3))
* **security:** log no part of a URL refused at ingest ([#2704](https://github.com/prebid/salesagent/issues/2704)) ([abbb99f](https://github.com/prebid/salesagent/commit/abbb99f40e117384cfd76f3dec00368e656de3df))
* **security:** log only scheme and host for URLs refused at ingest ([4db7064](https://github.com/prebid/salesagent/commit/4db7064aa3b0ff96eee44497af82f47faead82cd))
* **security:** redirect failed account creates by route name, and log no API key prefix ([#2833](https://github.com/prebid/salesagent/issues/2833)) ([f06a5bf](https://github.com/prebid/salesagent/commit/f06a5bf16c8ef09d5493b96f040562d619770f78))
* **security:** refuse unparsable URLs instead of raising ValueError ([#2707](https://github.com/prebid/salesagent/issues/2707)) ([71ed30b](https://github.com/prebid/salesagent/commit/71ed30b693e6a5abcf001e30bfc7170a520549a9))
* **security:** remove the base image's pip from the runtime image ([#2705](https://github.com/prebid/salesagent/issues/2705)) ([7c39f02](https://github.com/prebid/salesagent/commit/7c39f025164e75620153edaa0da016f6c56b8447))
* **security:** resolve tenant favicon dir with a recognised path check ([#2703](https://github.com/prebid/salesagent/issues/2703)) ([23a75cf](https://github.com/prebid/salesagent/commit/23a75cfd26b73e61c20439148c9ebd640f992c55))
* share tenant provisioning and grade first-run startup ([6921f9c](https://github.com/prebid/salesagent/commit/6921f9cc11e5b994e90a07c730ecb1a141254cc7))
* **sync:** record a sync's failure best effort, so a database outage still ends in SyncFailed ([bddc742](https://github.com/prebid/salesagent/commit/bddc742fafe814ef0e5083926e7113d1e7fe6685))
* **sync:** record a sync's failure best effort, so a database outage still ends in SyncFailed ([075b722](https://github.com/prebid/salesagent/commit/075b722ab6c7e2083f4025f634516b3609f7681c))
* **sync:** record a sync's failure best effort, so a database outage still ends in SyncFailed ([#2801](https://github.com/prebid/salesagent/issues/2801)) ([bddc742](https://github.com/prebid/salesagent/commit/bddc742fafe814ef0e5083926e7113d1e7fe6685))
* **tasks:** drop webhook secrets from get_task_status history ([fd9fe84](https://github.com/prebid/salesagent/commit/fd9fe843be1b8cc801c860dd565b54df69ef27b0))
* **tasks:** drop webhook secrets from get_task_status history ([9a78893](https://github.com/prebid/salesagent/commit/9a78893f7180d431e09331126a1076d63cbea5fc)), refs [#2688](https://github.com/prebid/salesagent/issues/2688)
* **tasks:** drop webhook secrets from get_task_status history ([#2795](https://github.com/prebid/salesagent/issues/2795)) ([fd9fe84](https://github.com/prebid/salesagent/commit/fd9fe843be1b8cc801c860dd565b54df69ef27b0))
* **test:** build a factory's parent row only when no id names it  [[#2658](https://github.com/prebid/salesagent/issues/2658)] ([#2659](https://github.com/prebid/salesagent/issues/2659)) ([d199006](https://github.com/prebid/salesagent/commit/d199006c572f781b950a07b478fb3ebef26300ea))
* **tests:** allow the real deployment startup budget ([2450a83](https://github.com/prebid/salesagent/commit/2450a837571589032c9193caa1c322e0c0eb18ee))
* **tests:** clear migrated rows before resetting revisions ([81655cf](https://github.com/prebid/salesagent/commit/81655cfd21cf551733008f3886e86d003a008a59))
* **tests:** cover missing buying_mode brief default ([#2719](https://github.com/prebid/salesagent/issues/2719)) ([123e9b3](https://github.com/prebid/salesagent/commit/123e9b351878c65c418c0f56fdd443ed672859d7))
* **tests:** give the inventory sync refusal a unique scenario ID ([#2970](https://github.com/prebid/salesagent/issues/2970)) ([dafb53c](https://github.com/prebid/salesagent/commit/dafb53c4888ed0bd00281ec8aca140560ab9a126))
* **tests:** import SubFactory for signing keyid factory ([3837990](https://github.com/prebid/salesagent/commit/38379904c6c3517387d10abd59f7bb413855d135))
* **tests:** keep the e2e port allocator within 0-65535 on Windows ([#2923](https://github.com/prebid/salesagent/issues/2923)) ([a4c069d](https://github.com/prebid/salesagent/commit/a4c069d5dde537aec0f0a1447c90d3ea7ac50573))
* **tests:** make timestamptz migration tenant seed idempotent ([a56288a](https://github.com/prebid/salesagent/commit/a56288a5a105125bc3a35fbe8c7449fef774c305))
* **tests:** make timestamptz migration tenant seed idempotent ([1b9f559](https://github.com/prebid/salesagent/commit/1b9f559d355b77163d92e711651a41d9ac44dbd7))
* **tests:** share advisory matching across wire assertions ([08f5003](https://github.com/prebid/salesagent/commit/08f5003066a4ad3623e64f58cf61ac637349b66a))
* **tests:** share advisory wire position assertions ([9c153f8](https://github.com/prebid/salesagent/commit/9c153f8a6f1324aabeb9f217bf1b11750a708e75))
* traffic each creative to the ad server as its canonical kind (display_tag, html) ([#2582](https://github.com/prebid/salesagent/issues/2582)) ([8f8367e](https://github.com/prebid/salesagent/commit/8f8367efcce5241b63f55e8f633524fc06799b52))
* update_media_buy refuses a creative assignment for a package its buy does not hold ([#2664](https://github.com/prebid/salesagent/issues/2664)) ([5ca25fe](https://github.com/prebid/salesagent/commit/5ca25febdec1a3f18d900bf1f8a568831e883a5e))
* use persisted-value advisories for degraded reads ([b820094](https://github.com/prebid/salesagent/commit/b8200944e426e381f33fc12a12f25d2378042454))
* use persisted-value advisories for degraded reads ([#2521](https://github.com/prebid/salesagent/issues/2521)) ([b820094](https://github.com/prebid/salesagent/commit/b8200944e426e381f33fc12a12f25d2378042454))


### Performance Improvements

* **tests:** reuse first-run Admin installations ([51672e3](https://github.com/prebid/salesagent/commit/51672e3a00e702872c42bd3d5e5002724c433302))


### Code Refactoring

* add the AdvertisingPolicy model and type the advertising_policy column ([477c642](https://github.com/prebid/salesagent/commit/477c642ef43e3aa48ed7b76a814f4da09541e377))
* **admin:** approve a workflow step in a WorkflowUoW ([f50518a](https://github.com/prebid/salesagent/commit/f50518a87f321ae4df3240bb24057b4c569ffb4c))
* **admin:** refuse a missing tenant on the Policy page through require() ([c1f0cc7](https://github.com/prebid/salesagent/commit/c1f0cc707568afa7c1b24f03fb530085afeb2323))
* **gam:** translate GAM vendor failures at the adapter boundary into GAMCallFailed ([#2670](https://github.com/prebid/salesagent/issues/2670)) ([7cbf1cb](https://github.com/prebid/salesagent/commit/7cbf1cb09bceca5e49731ce90c28e831f181ebb1))
* read the typed AdvertisingPolicy in every advertising_policy reader ([7896f9f](https://github.com/prebid/salesagent/commit/7896f9fe966e0d467fae90d4d3916d639ebfd3e7)), refs [#2696](https://github.com/prebid/salesagent/issues/2696)
* record a sync job's failure in its own unit of work ([#2673](https://github.com/prebid/salesagent/issues/2673)) ([c398b30](https://github.com/prebid/salesagent/commit/c398b30bcce728f9ce14e93d7b9ab32529c4a249))
* retire the last FIXME([#1388](https://github.com/prebid/salesagent/issues/1388)) markers and closed-issue citations ([#2820](https://github.com/prebid/salesagent/issues/2820)) ([a26b51c](https://github.com/prebid/salesagent/commit/a26b51c6149e26365f6c528ab53f770cfa51e7b4))
* reuse base repository wiring for tenant provisioning ([40e82d1](https://github.com/prebid/salesagent/commit/40e82d1f7325e3a4442f23d9f9743de1ee97c4f4))
* share admin form model validation ([a8aa139](https://github.com/prebid/salesagent/commit/a8aa139eaef813e55c889b5b2eda9b7f0369881b))
* share database fail-fast policy ([183e565](https://github.com/prebid/salesagent/commit/183e56505c14abf6e78e4568c19f01706f1a36fe))
* share GAM callback test setup ([b4237c6](https://github.com/prebid/salesagent/commit/b4237c6f2414a3c604c049a846fde5ec1c65de87))
* **tests:** share failed activity assertion ([4f92cf6](https://github.com/prebid/salesagent/commit/4f92cf6100bf7347bd175d50afb38b9e96811851))


### Documentation

* ask contributors and agents to update guides in the same PR ([#2865](https://github.com/prebid/salesagent/issues/2865)) ([47271e4](https://github.com/prebid/salesagent/commit/47271e48f7aa9959812ec5db93a668329abfe78c))
* ask re-reviews to converge on the issue's outcome ([#2713](https://github.com/prebid/salesagent/issues/2713)) ([9591f1d](https://github.com/prebid/salesagent/commit/9591f1d8e1f4294459ce698ae4a515cc7cd14d29))
* clarify data preservation in reversible migrations ([#2852](https://github.com/prebid/salesagent/issues/2852)) ([d8f6c46](https://github.com/prebid/salesagent/commit/d8f6c46086bfd49be2fffc836111fdd4a7ae8c7b))
* drop merged PRs from the AWS deployment guide ([#2863](https://github.com/prebid/salesagent/issues/2863)) ([500ba06](https://github.com/prebid/salesagent/commit/500ba06fde44de0ac9a17deae4c2c58f75b100b9))
* drop merged PRs from the VM deployment guide ([#2862](https://github.com/prebid/salesagent/issues/2862)) ([0c4c25b](https://github.com/prebid/salesagent/commit/0c4c25b8be6d88e5f846e1b19da7f09a0491b1eb))
* generate the Admin UI route reference and gate it in make quality ([#2633](https://github.com/prebid/salesagent/issues/2633)) ([1685f54](https://github.com/prebid/salesagent/commit/1685f54c659fc980b31535e7bd01a63c07d7a1d7))
* make the quickstart followable top to bottom (OAuth first, tenant header in the first agent call) ([#2623](https://github.com/prebid/salesagent/issues/2623)) ([a1625cc](https://github.com/prebid/salesagent/commit/a1625cc7929bc05a8f098bdcc59c4d84a452dbc8))
* say where a task's own error codes live in the written spec ([#2727](https://github.com/prebid/salesagent/issues/2727)) ([7771276](https://github.com/prebid/salesagent/commit/7771276bd7250ca00bbb311775a35d752edd05ef))
* scope DRY to single sources of truth; allow test and glue repetition ([#2936](https://github.com/prebid/salesagent/issues/2936)) ([3553b9e](https://github.com/prebid/salesagent/commit/3553b9ec3b7d20fbd634354dc6dba292d3c528fd))
* update two guides that cite closed issues as open work ([#2864](https://github.com/prebid/salesagent/issues/2864)) ([750bfc1](https://github.com/prebid/salesagent/commit/750bfc1b7044533ff55906a54ead46cc980f2dc4))

## [3.1.0](https://github.com/prebid/salesagent/compare/v3.0.1...v3.1.0) (2026-11-23)


### Features

* add atomic scheduler webhook sequence reservations ([#2548](https://github.com/prebid/salesagent/issues/2548)) ([2973172](https://github.com/prebid/salesagent/commit/2973172f2ce24f20f8052841e9f2643ddd398ba1))


### Bug Fixes

* **admin:** channel picker offers only MediaChannel values; repair stored channels [[#1532](https://github.com/prebid/salesagent/issues/1532)] ([#2450](https://github.com/prebid/salesagent/issues/2450)) ([7a9590a](https://github.com/prebid/salesagent/commit/7a9590add1f96ef46dad1b9855403039adc16ec4))
* **admin:** delete is_tenant_admin, which filtered on a User.is_admin column that never existed ([#2689](https://github.com/prebid/salesagent/issues/2689)) ([4248cbb](https://github.com/prebid/salesagent/commit/4248cbbbb6b65ce0b8b725195ba1b41f2b23f0d9))
* **admin:** enforce tenant user roles ([#2566](https://github.com/prebid/salesagent/issues/2566)) ([fbd0855](https://github.com/prebid/salesagent/commit/fbd0855e27f462b835f6583e8594928757731c43))
* **admin:** keep the policy the Policy page saves, and sign the Logfire test in as an admin ([#2691](https://github.com/prebid/salesagent/issues/2691)) ([b407f04](https://github.com/prebid/salesagent/commit/b407f04175a5e0aa4135d3e6b93144d6be9099e3))
* **admin:** link the Accounts and Signing Keys pages from tenant navigation ([#2625](https://github.com/prebid/salesagent/issues/2625)) ([0d2078e](https://github.com/prebid/salesagent/commit/0d2078ea899112b1ba00c139331e397aeb42c314))
* **admin:** prove tenant membership on five tenant-scoped admin routes [[#2203](https://github.com/prebid/salesagent/issues/2203)] ([#2231](https://github.com/prebid/salesagent/issues/2231)) ([f9db74e](https://github.com/prebid/salesagent/commit/f9db74e58f10432ba13667a5fb5a5cdfcad31369))
* **admin:** put the six GAM reporting routes on require_tenant_access [[#2204](https://github.com/prebid/salesagent/issues/2204)] ([#2322](https://github.com/prebid/salesagent/issues/2322)) ([6e7933d](https://github.com/prebid/salesagent/commit/6e7933d67bee992eed47d6b5e3e168a5b92b75bc))
* **admin:** setup checklist's AI task follows the tenant's AI configuration ([#2627](https://github.com/prebid/salesagent/issues/2627)) ([c47c3f8](https://github.com/prebid/salesagent/commit/c47c3f88ea6e1d085b2b983e869c96b9f38a4a61))
* **admin:** signing-keys page and setup checklist tell a lost KEK apart from a revoked key ([#2626](https://github.com/prebid/salesagent/issues/2626)) ([1e40b2e](https://github.com/prebid/salesagent/commit/1e40b2e2dd1ff1e2b9fa7fa9440cb452022f5ec1))
* **admin:** stop returning exception text in admin error responses ([#2571](https://github.com/prebid/salesagent/issues/2571)) ([0990ad2](https://github.com/prebid/salesagent/commit/0990ad27ffd72046742070b842b5158bb7db64e3))
* **ci:** sign release images by name and digest, not the dropped image_tags output ([#2574](https://github.com/prebid/salesagent/issues/2574)) ([6b14bd4](https://github.com/prebid/salesagent/commit/6b14bd4d909d6c3cfc4259ed4b80144acb7fbc42))
* **ci:** update vulnerable dependencies in the creative-agent image ([#2570](https://github.com/prebid/salesagent/issues/2570)) ([56abb65](https://github.com/prebid/salesagent/commit/56abb65f2acfd97ad99943a20321fa9f54b78966))
* isolate per-buy failures in media buy status scheduler ([#1719](https://github.com/prebid/salesagent/issues/1719)) ([ec4c83f](https://github.com/prebid/salesagent/commit/ec4c83f1fe7f71d6feded91deede810aa675f447))
* keep every log record on one line through the formatters ([#2569](https://github.com/prebid/salesagent/issues/2569)) ([581c59c](https://github.com/prebid/salesagent/commit/581c59c99eb83e6fdfaa1fa8e528f6fc24e4b321))
* **test-stack:** give each stack a unique name and reap its network ([#2674](https://github.com/prebid/salesagent/issues/2674)) ([85f40cd](https://github.com/prebid/salesagent/commit/85f40cde72363c3d0933ad1aeae13193622e307c))
* **test:** stub docker in the run_all_tests contract test ([#2588](https://github.com/prebid/salesagent/issues/2588)) ([d82e7a1](https://github.com/prebid/salesagent/commit/d82e7a1be07949031cc17722cc38d6ebecdb576e))


### Documentation

* add scope and review norms for agents ([#2642](https://github.com/prebid/salesagent/issues/2642)) ([1b6d088](https://github.com/prebid/salesagent/commit/1b6d088611b452e1b1b80588c4c0403922930f8e))
* correct the Admin UI test documentation ([#2632](https://github.com/prebid/salesagent/issues/2632)) ([b4e4b46](https://github.com/prebid/salesagent/commit/b4e4b46dba7ae0e493a221fe3d30ca0b1d95d413))
* correct the Admin UI troubleshooting entries ([#2635](https://github.com/prebid/salesagent/issues/2635)) ([5e442e8](https://github.com/prebid/salesagent/commit/5e442e8aac1f1bb8c1e96145985b216add515b05))
* correct the existing user guides against the templates ([#2631](https://github.com/prebid/salesagent/issues/2631)) ([56c4647](https://github.com/prebid/salesagent/commit/56c46470c4a2ace34723a14ad2528a17937d8dc0))
* describe the admin access checks as the code applies them ([#2630](https://github.com/prebid/salesagent/issues/2630)) ([0ddf3b6](https://github.com/prebid/salesagent/commit/0ddf3b63d8296ddcd66938db5de57a4875651335))
* fix stale ports, menu names, and the MCP client example ([#2629](https://github.com/prebid/salesagent/issues/2629)) ([c34782e](https://github.com/prebid/salesagent/commit/c34782e51e4dcbba1ae86e0f865ada365afaca83))
* forbid line-number references in living docs ([#2612](https://github.com/prebid/salesagent/issues/2612)) ([a77edd5](https://github.com/prebid/salesagent/commit/a77edd519c79db9777a2f0636f0e3712a83e912d))
* make the first sign-in of every deployment guide work ([#2634](https://github.com/prebid/salesagent/issues/2634)) ([4da336c](https://github.com/prebid/salesagent/commit/4da336c33b6006bcd0ad76c295525473d4a0db44))
* trim CLAUDE.md from 54K to 37K — rules without narratives ([#2578](https://github.com/prebid/salesagent/issues/2578)) ([24b9895](https://github.com/prebid/salesagent/commit/24b98958fa25251122813218c8cbfb953ee45751))

## [3.0.1](https://github.com/prebid/salesagent/compare/v3.0.0...v3.0.1) (2026-11-18)


### Bug Fixes

* **docker:** refresh base image digests and apply Debian security updates ([#2567](https://github.com/prebid/salesagent/issues/2567)) ([6e96773](https://github.com/prebid/salesagent/commit/6e96773bc64452d3f9fa5b3e0e90eb0854f634d5))

## [3.0.0](https://github.com/prebid/salesagent/compare/v2.0.0...v3.0.0) (2026-11-18)

### ⚠ BREAKING CHANGES

* Several migrations stop the upgrade until data or configuration is fixed (missing or malformed `virtual_host`, unknown media buy statuses, creatives with no canonical format, legacy publisher selections, undecryptable legacy Gemini keys, GAM refresh tokens without `ENCRYPTION_KEY`). See [docs/releases/3.0.0.md](docs/releases/3.0.0.md) before upgrading.
* `ENCRYPTION_KEY` is required for tenants that use GAM OAuth credentials; the refresh token is encrypted at rest.
* Publishers and their properties come from each publisher's `adagents.json` (`publisher_partners` becomes `publishers`, `authorized_properties` is dropped); the tenant format catalog and the mock adapter's `dry_run` are removed.
* Buyer-facing changes: the AdCP 3.2 canonical format model with adcp 9.x, one error-code table, the `completed_views` rename and the media-buy status taxonomy.


### Features

* 1407 list creatives concept ids ([#1493](https://github.com/prebid/salesagent/issues/1493)) ([b46d824](https://github.com/prebid/salesagent/commit/b46d8243759b1286fcca1bc12fa74896fd6e491b))
* add GET /tls/ask so a reverse proxy can gate on-demand TLS by tenant host ([#2313](https://github.com/prebid/salesagent/issues/2313)) ([f76f394](https://github.com/prebid/salesagent/commit/f76f39433e47a1fe83b33aef9e2a8179b4bf9060))
* creatives rewrite on the AdCP 3.2 canonical format model, with adcp 9.x ([#2474](https://github.com/prebid/salesagent/issues/2474)) ([deba440](https://github.com/prebid/salesagent/commit/deba440ad101e3b954e9336eaf19b2de5a8665ac))
* derive each product's publishers and format options from the publisher's stored adagents.json ([#2330](https://github.com/prebid/salesagent/issues/2330)) ([96b5b25](https://github.com/prebid/salesagent/commit/96b5b25171b88d222289d907dc5b02b372bcd2e8))
* one code table for every buyer-facing error, plus the AdCP 3.1.1 capabilities/accounts contract ([#1721](https://github.com/prebid/salesagent/issues/1721)) ([2a96134](https://github.com/prebid/salesagent/commit/2a9613498cbadfd8d97b316acba815d1dd1bff04))
* populate concept_id/concept_name from GAM order ([#1506](https://github.com/prebid/salesagent/issues/1506)) ([#1509](https://github.com/prebid/salesagent/issues/1509)) ([c30e86e](https://github.com/prebid/salesagent/commit/c30e86e42d3c5b28cbde9863a3cf8fc391d4e0d5))
* route all outbound HTTP through one SSRF-guarded seam ([#1802](https://github.com/prebid/salesagent/issues/1802)) ([f9e82da](https://github.com/prebid/salesagent/commit/f9e82da6a250d9e89237634e218eeb671e57ed0d))
* **skills:** ticket-start and prime for per-ticket worktree setup and session orientation ([#1787](https://github.com/prebid/salesagent/issues/1787)) ([fd90b69](https://github.com/prebid/salesagent/commit/fd90b69a802c383cb240ec889d97d35a032d3997))
* UC-002/003 validation wiring + canonical error-code reconciliation on adcp 5.7 ([#1417](https://github.com/prebid/salesagent/issues/1417)) ([9ac08da](https://github.com/prebid/salesagent/commit/9ac08dad3860819ca758109037706e229bb16a5a))
* validation-harness base — adcp 6.6 consolidation, e2e fixture dedup, CI e2e_rest hardening (stacked on [#1417](https://github.com/prebid/salesagent/issues/1417)/[#1430](https://github.com/prebid/salesagent/issues/1430)/[#1567](https://github.com/prebid/salesagent/issues/1567)) ([#1585](https://github.com/prebid/salesagent/issues/1585)) ([c45b0b1](https://github.com/prebid/salesagent/commit/c45b0b1f0c37274175cf04b79145600c7e3a2d61))


### Bug Fixes

* **a2a:** make A2A and MCP conformance gradable — 0 graded checks to 49 passing on both protocols ([#2191](https://github.com/prebid/salesagent/issues/2191)) ([a8f5911](https://github.com/prebid/salesagent/commit/a8f5911a93847f05c5f1f37e658ea215981d7553))
* **a2a:** return TaskNotFoundError (-32001) for an unknown task id ([#1648](https://github.com/prebid/salesagent/issues/1648)) ([8cb8d0e](https://github.com/prebid/salesagent/commit/8cb8d0ed6a48d77b51082596ca2190e6c16215fe))
* **a2a:** validate skill names and register returned tasks ([#2457](https://github.com/prebid/salesagent/issues/2457)) ([8274f8e](https://github.com/prebid/salesagent/commit/8274f8ebf6801250432d39c53ba665bdf80aa57d))
* accept adagents.json entries that name the agent's MCP or A2A endpoint ([#2325](https://github.com/prebid/salesagent/issues/2325)) ([c5af7bb](https://github.com/prebid/salesagent/commit/c5af7bb7d4bdda2ea2677b890e394a294d6deb96))
* address [#1508](https://github.com/prebid/salesagent/issues/1508) CodeQL round — sanitize CR/LF in blob-drop log attribution ([ccb980b](https://github.com/prebid/salesagent/commit/ccb980bc756d9ca052574fbbb08edccb46fbd58a))
* address [#1508](https://github.com/prebid/salesagent/issues/1508) review round 2 — all-wire coercion, no-quiet-failures, assets ([f904ef4](https://github.com/prebid/salesagent/commit/f904ef47b7eb9f1a33d3c6f330e01f59ba0ce490))
* address [#1508](https://github.com/prebid/salesagent/issues/1508) review round 3 — attribution oracle + doc accuracy ([5cc0497](https://github.com/prebid/salesagent/commit/5cc0497d63fa996c3e3d45b076bd836ddfe27ee3))
* address [#1508](https://github.com/prebid/salesagent/issues/1508) review round 4 — dedup blob-drop emitter + seed helper ([eb2baa4](https://github.com/prebid/salesagent/commit/eb2baa49dcb9d9304c94ec69ca659cfd03bd0c08))
* **admin:** always fetch fresh custom targeting values in the targeting widget ([#2441](https://github.com/prebid/salesagent/issues/2441)) ([e575a92](https://github.com/prebid/salesagent/commit/e575a927696b93861e61afa427bf904df2596213))
* **admin:** bind GAM OAuth callback to the session that authorized it ([#2296](https://github.com/prebid/salesagent/issues/2296)) ([08e3d8c](https://github.com/prebid/salesagent/commit/08e3d8c16f627ce1299bdfb7d0a6bf3976e4448e))
* **admin:** CSRF protection; GAM refresh token write-only and encrypted at rest (GHSA-jfcg-v466-cp2j) ([34246fb](https://github.com/prebid/salesagent/commit/34246fbb9f67839357310da9fe56ac35b125fad9))
* **admin:** encrypt the GAM refresh token at rest ([a950117](https://github.com/prebid/salesagent/commit/a950117f20464a4044f7406f83fc959d369d46af))
* **admin:** never render the stored GAM refresh token ([8c6bc18](https://github.com/prebid/salesagent/commit/8c6bc181754b8c0c3f38c379a593b5fcda0c3ad4))
* **admin:** refuse cross-origin state-changing requests ([cb8c882](https://github.com/prebid/salesagent/commit/cb8c88297bcd25772d1f4d7f7ca5d0c6b8a98b85))
* **admin:** refuse foreign-key ciphertext in the token migration; drop a decrypting read ([20c2cc2](https://github.com/prebid/salesagent/commit/20c2cc299b7b80cec4310653f76dc09fa5e783a4))
* **admin:** Save Account Settings submits nothing (nested favicon forms) ([#2358](https://github.com/prebid/salesagent/issues/2358)) ([713aee8](https://github.com/prebid/salesagent/commit/713aee8b5b498b7dcc4298ea8509ee35ec1f6ba8))
* **admin:** use the stored GAM token only for OAuth tenants; make the page test real ([3c342c0](https://github.com/prebid/salesagent/commit/3c342c07f1def338d49c9dee2f9a4894ee2e7d21))
* advertise only backed creative-agent capabilities (drop unbacked 'delivery') ([#1543](https://github.com/prebid/salesagent/issues/1543)) ([c0b447b](https://github.com/prebid/salesagent/commit/c0b447b6a359a2354660e66a4c35cd7d6860359a))
* bound the approval thread's lifetime so a caller can cancel or join it ([#2159](https://github.com/prebid/salesagent/issues/2159)) ([da3b9cd](https://github.com/prebid/salesagent/commit/da3b9cd9f84952da8b38cf2f05399eedad8a612b))
* bump pillow&gt;=12.3.0 and pin click&gt;=8.3.3 for CVE fixes ([#1599](https://github.com/prebid/salesagent/issues/1599)) ([0c8c923](https://github.com/prebid/salesagent/commit/0c8c923edadaf7b7ddffa8fd5abbbb503a4131d9))
* bump reference creative agent to adcp v3.1.25 and keep canonical_parameters format_kind/params ([#2305](https://github.com/prebid/salesagent/issues/2305)) ([7331d41](https://github.com/prebid/salesagent/commit/7331d41049c395cedd537c4fe508efbcd65a55f7))
* **ci:** check runner disk headroom before reclaiming toolchains ([#2541](https://github.com/prebid/salesagent/issues/2541)) ([1f26d3a](https://github.com/prebid/salesagent/commit/1f26d3a62a2aa2093eac19eaecca70e340129610))
* coerce malformed tags blob in list_creatives (untyped-blob crash) ([#1508](https://github.com/prebid/salesagent/issues/1508)) ([eccc45a](https://github.com/prebid/salesagent/commit/eccc45a7669adf04531878b8d88e6330be3a90f6))
* coerce malformed tags blob in list_creatives (untyped-blob crash) ([#1508](https://github.com/prebid/salesagent/issues/1508)) ([c19f1dd](https://github.com/prebid/salesagent/commit/c19f1dd4e5a55259cdd15f379d8d2db235835ebf))
* **docker:** keep the Trivy DB out of the image and stop storing /app and the venv twice ([#2356](https://github.com/prebid/salesagent/issues/2356)) ([f92de9b](https://github.com/prebid/salesagent/commit/f92de9b2343987cd8b185d74185af5fbeb98fba5))
* expect SERVICE_UNAVAILABLE for UC-019 targeting rehydration BDD ([#1649](https://github.com/prebid/salesagent/issues/1649)) ([40aacea](https://github.com/prebid/salesagent/commit/40aacea1d7bd0aebde756330d51886272176062e)), closes [#1571](https://github.com/prebid/salesagent/issues/1571)
* **gam:** build product custom targeting through the targeting builder ([#2525](https://github.com/prebid/salesagent/issues/2525)) ([dac9593](https://github.com/prebid/salesagent/commit/dac95935e94115859aceb58b1fee7d00c3efd077))
* **gam:** correct GAM booking, creative trafficking, geo targeting and delivery reporting ([#2498](https://github.com/prebid/salesagent/issues/2498)) ([b656e78](https://github.com/prebid/salesagent/commit/b656e78f319e01dedebb333ec4e6d2003c56566e))
* **get_products:** coerce string brand URL shorthand to BrandReference ([#1324](https://github.com/prebid/salesagent/issues/1324)) ([#1537](https://github.com/prebid/salesagent/issues/1537)) ([fd4a5d1](https://github.com/prebid/salesagent/commit/fd4a5d141263ff50bd6410f8b42db4c79c3a2fbb))
* map ADCP exceptions to specific types in signals_agent_registry ([#1483](https://github.com/prebid/salesagent/issues/1483)) ([d441d4c](https://github.com/prebid/salesagent/commit/d441d4c3ba9c00f87c447659bd0071b462c857a9))
* pin AdCP schema validation to the installed SDK and fix the wire-serialization bugs it surfaced ([#1868](https://github.com/prebid/salesagent/issues/1868)) ([61611c3](https://github.com/prebid/salesagent/commit/61611c317b9b75f6161cff79ccb903b92728a3b0))
* point cron at the real sync script and probe the healthcheck through nginx (builds on [#2270](https://github.com/prebid/salesagent/issues/2270)) ([#2310](https://github.com/prebid/salesagent/issues/2310)) ([4267f6c](https://github.com/prebid/salesagent/commit/4267f6c976e7b53bee252629b2d8df54d6c1b9c7))
* publish MCP tool input schemas with their $defs and $ref intact ([#2411](https://github.com/prebid/salesagent/issues/2411)) ([2024271](https://github.com/prebid/salesagent/commit/2024271a35c93ba289b11bcc32ad91d7badc15ed))
* resolve the tenant's own AI configuration once, for ranking, policy checks and order naming ([#2167](https://github.com/prebid/salesagent/issues/2167)) ([48e8d9b](https://github.com/prebid/salesagent/commit/48e8d9b0c355050fed3a6347db3cb687b7d6c85e))
* run the unit suite under xdist — an unserializable report was silently truncating the session ([#2091](https://github.com/prebid/salesagent/issues/2091)) ([9df6dff](https://github.com/prebid/salesagent/commit/9df6dff905095cf0242e42b34c5c3302d2d276e8))
* **security:** SSRF-validate protocol push and reporting webhook URLs ([#1697](https://github.com/prebid/salesagent/issues/1697)) ([d912a7e](https://github.com/prebid/salesagent/commit/d912a7ee9a1f56ac7c213035bdffee678af56425))
* seed catalog format ids in setup scripts and sample data ([#2311](https://github.com/prebid/salesagent/issues/2311)) ([848dbca](https://github.com/prebid/salesagent/commit/848dbca4fd41035a3cd87ee7a43b044001ec1e97))
* spec delivery wire — completed_views rename and media-buy status taxonomy ([#1545](https://github.com/prebid/salesagent/issues/1545)) ([5618240](https://github.com/prebid/salesagent/commit/5618240aaf31ee1660309517b43a1b038d1fc62c))
* **test:** give the per-worker health wait one shared deadline ([#2502](https://github.com/prebid/salesagent/issues/2502)) ([8daf97f](https://github.com/prebid/salesagent/commit/8daf97fc800a0116efc08e307179fa94fe2ad8b4))
* **test:** patch the GAM OAuth settings after the admin app loads them ([#2565](https://github.com/prebid/salesagent/issues/2565)) ([18742de](https://github.com/prebid/salesagent/commit/18742deed7a32c50a85481bc7510d57a6c2d1697))
* **tests:** write ast-grep probes into a staged root, not the live source tree ([#2297](https://github.com/prebid/salesagent/issues/2297)) ([9b10df0](https://github.com/prebid/salesagent/commit/9b10df070e67b3dcad38dd68a5325fb1442a6edf))
* trip the database fail-fast only when the server never answered ([#2329](https://github.com/prebid/salesagent/issues/2329)) ([28a257e](https://github.com/prebid/salesagent/commit/28a257e373d8e895f1072933f730ee4d1ee570d3))
* upgrade mcp for CVE-2026-59950 ([#1674](https://github.com/prebid/salesagent/issues/1674)) ([324e0c1](https://github.com/prebid/salesagent/commit/324e0c14b130fc396fa5a667150b35cf5b9d01fc))
* verify every pending property in admin "Verify all" ([#2312](https://github.com/prebid/salesagent/issues/2312)) ([2dcc7eb](https://github.com/prebid/salesagent/commit/2dcc7eb0d093de953e0c094e61fc3f4cd798970e))
* wrap MCP TypeAdapter validation errors ([#1534](https://github.com/prebid/salesagent/issues/1534)) ([61d6399](https://github.com/prebid/salesagent/commit/61d6399fa81c6802467a79b9b483d08a515dd69f))


### Performance Improvements

* parallelize the test suite — scenario-level BDD distribution, tmpfs test DB, opt-in xdist ([#1572](https://github.com/prebid/salesagent/issues/1572)) ([2b487cc](https://github.com/prebid/salesagent/commit/2b487cc47e2100d3dcec371c2cdb0312aa29e65f))
* **test:** read what the run published instead of re-running it ([#2189](https://github.com/prebid/salesagent/issues/2189)) ([b42c810](https://github.com/prebid/salesagent/commit/b42c810498a5eec298afbd11201df4932ce2700c))


### Code Refactoring

* **test:** drop on-disk probe in allowlist-diff self-tests ([#1541](https://github.com/prebid/salesagent/issues/1541)) ([941061d](https://github.com/prebid/salesagent/commit/941061d4c2d8aa39e237373c60a7c8b9e46551fd)), closes [#1467](https://github.com/prebid/salesagent/issues/1467)


### Documentation

* add a single VM deployment guide with Compose and Caddy examples ([#2321](https://github.com/prebid/salesagent/issues/2321)) ([7ed62b8](https://github.com/prebid/salesagent/commit/7ed62b87ddad492bed62498ed1428a93b0a53944))
* add an AWS deployment guide with Terraform (ECS Fargate, RDS, ALB) ([#2323](https://github.com/prebid/salesagent/issues/2323)) ([5b655d5](https://github.com/prebid/salesagent/commit/5b655d548b53baecc37c174e950469cefbfd5991))
* **adr:** honest [#1228](https://github.com/prebid/salesagent/issues/1228) F1/F2/G2 quality-amnesty policy (ADR-009) ([#1579](https://github.com/prebid/salesagent/issues/1579)) ([06f8987](https://github.com/prebid/salesagent/commit/06f89876ed9eb08a03d3c2b3b220de5e037d25b5))
* **bdd:** annotate UC-019 SERVICE_UNAVAILABLE wire-code rationale ([#1656](https://github.com/prebid/salesagent/issues/1656)) ([6dd3137](https://github.com/prebid/salesagent/commit/6dd3137d5b6b16b8bd534574ab7e47b67d1f3277))
* correct G2 obligation-allowlist docstring ([#1609](https://github.com/prebid/salesagent/issues/1609)) ([#1612](https://github.com/prebid/salesagent/issues/1612)) ([2aaca62](https://github.com/prebid/salesagent/commit/2aaca623bf5b59949001418d78a8a29e95afb9c4))
* correct README and CLAUDE.md accuracy and state alpha status ([#1542](https://github.com/prebid/salesagent/issues/1542)) ([6cb8567](https://github.com/prebid/salesagent/commit/6cb85676842ab0a2f615c753e92de1ec3a6419a4))
* document the architecture, state the engineering standards, and reorganize the docs tree ([#2177](https://github.com/prebid/salesagent/issues/2177)) ([6c378a6](https://github.com/prebid/salesagent/commit/6c378a6763d4fbf21451607ee7af0457cbf5fdbd))
* name the adapter attributes the base class reads in the schema design doc ([#2361](https://github.com/prebid/salesagent/issues/2361)) ([25f67a8](https://github.com/prebid/salesagent/commit/25f67a8deb7db4ab540e7c785f3b2bf910fe6520))
* Note Code Quality path exclusion unavailable ([#1422](https://github.com/prebid/salesagent/issues/1422)) ([#1562](https://github.com/prebid/salesagent/issues/1562)) ([39f5a79](https://github.com/prebid/salesagent/commit/39f5a7956d37caa290b493983324d345908c372e))
* remove developer-specific file paths ([#2228](https://github.com/prebid/salesagent/issues/2228)) ([9984648](https://github.com/prebid/salesagent/commit/99846481909ffbb51452a24e82710c51968f382c))

## [2.0.0](https://github.com/prebid/salesagent/compare/v1.7.0...v2.0.0) (2026-07-01)


### ⚠ BREAKING CHANGES

* **idempotency:** CreateMediaBuyRequest.idempotency_key is now REQUIRED, inheriting the adcp library field (str, MinLen 16, MaxLen 255, pattern limited to [A-Za-z0-9_.:-]) -- the create-side optional override is deleted and its schema-inheritance allowlist entry removed. A missing key rejects as VALIDATION_ERROR at the schema boundary (the storyboard missing_key step); the MCP/A2A wrappers omit the kwarg when absent so the wire message is the spec's "Field required", not a None type error. update_media_buy and sync_* keys stay optional -- a deliberate create-first rollout, since the update BDD contract still encodes optional keys.

### Features

* add CPA and time-based pricing model support (AdCP 3.1) ([#1473](https://github.com/prebid/salesagent/issues/1473)) ([970c0e1](https://github.com/prebid/salesagent/commit/970c0e1d147f5b9d13924ff9f7f771269e4051cf))
* **bdd:** render UC-011/019/026 feature files to AdCP 3.1 (merge mode) ([4e9c183](https://github.com/prebid/salesagent/commit/4e9c183ec2dec1c34968333ee970def7b28b4e7b))
* behavioral test foundation for safe refactoring — BDD harness, 10 use cases, 4-transport coverage ([#1335](https://github.com/prebid/salesagent/issues/1335)) ([61f6ad9](https://github.com/prebid/salesagent/commit/61f6ad9a293cf9a1347d3708ed702feedabbe171))
* **ci:** parallel BDD CI shards with merged coverage (stacked on PR3) ([#1379](https://github.com/prebid/salesagent/issues/1379)) ([19d3efd](https://github.com/prebid/salesagent/commit/19d3efd5499defa5df24714b3ea283a3e00553d1))
* **idempotency:** success-cache replay (PR 1 after error-emission) ([#1312](https://github.com/prebid/salesagent/issues/1312)) ([b94ab97](https://github.com/prebid/salesagent/commit/b94ab979b89bdd25f322267167513b4a08025b61))
* implement by_device_type breakdown and truncation flags ([#1376](https://github.com/prebid/salesagent/issues/1376)) ([#1475](https://github.com/prebid/salesagent/issues/1475)) ([ab6840c](https://github.com/prebid/salesagent/commit/ab6840cad20c9f13b421296d7cd07634cf76c707))
* match list_creative_formats format_ids on (agent_url, id) federation pair ([#1411](https://github.com/prebid/salesagent/issues/1411)) ([#1479](https://github.com/prebid/salesagent/issues/1479)) ([c1802c3](https://github.com/prebid/salesagent/commit/c1802c3f699e7649e5aabd677c29ec2b10c83b5d))
* migrate to adcp 3.12.0 (rc.3 spec alignment) ([#1217](https://github.com/prebid/salesagent/issues/1217)) ([0cf4de7](https://github.com/prebid/salesagent/commit/0cf4de78ae98aee8bc2b9d168be1abb8ada3a23c))
* round-trip property_list and add collection_list on media-buy ([#1275](https://github.com/prebid/salesagent/issues/1275)) ([#1276](https://github.com/prebid/salesagent/issues/1276)) ([cfb7597](https://github.com/prebid/salesagent/commit/cfb7597da250caa65ab383ecea61f16a24b01f62))
* upgrade adcp SDK 3.12→4.3 and import protocol metadata ([#1266](https://github.com/prebid/salesagent/issues/1266)) ([5011855](https://github.com/prebid/salesagent/commit/5011855d7610b424b0064ac6c5e678dd0655e70f))


### Bug Fixes

* add explicit strict=False to pairwise zip() in uc002 (B905) ([f89201c](https://github.com/prebid/salesagent/commit/f89201cbef74749803e1ecc13158fd86c6e7969e))
* **agent-db:** resolve PROJECT_DIR to the worktree root, not the skill dir ([#1443](https://github.com/prebid/salesagent/issues/1443)) ([ad33521](https://github.com/prebid/salesagent/commit/ad335214cf8a13d24057bb7b8ab5a8b9451d38c6))
* apply selection_type inference to inventory profile publisher_properties ([#1174](https://github.com/prebid/salesagent/issues/1174)) ([a50ff50](https://github.com/prebid/salesagent/commit/a50ff500788a060a44e6a2274fb7070a51f887cc))
* **bdd:** add brand+op+sandbox account-resolution boundary branch ([67681ed](https://github.com/prebid/salesagent/commit/67681edc5258204c611a929f05ba8b09cbc8a1fe))
* **bdd:** add natural_key_sandbox account-resolution Given branch ([26540ea](https://github.com/prebid/salesagent/commit/26540eaf6910b4a5d40a95e77dfc8cae7326bc78))
* **bdd:** add reach_unit Given parser to stop status-column overflow ([9249071](https://github.com/prebid/salesagent/commit/924907133919aee21875ff60f5769391b5bfd133))
* **bdd:** parse space-separated status_filter so v3.1 values reach _impl ([0a9612c](https://github.com/prebid/salesagent/commit/0a9612cc4a6c7247f4a0dd323d1570da09274aa5))
* **bdd:** resolve 'media_buy_ids provided' boundary to an IDs request ([ed9633f](https://github.com/prebid/salesagent/commit/ed9633fc51ae2431e1cab52c25f094db8c52949f))
* **bdd:** revert too-broad request_params parser; xfail pending_* status filters ([2073994](https://github.com/prebid/salesagent/commit/2073994a98138d8b186bd4df36f535971fcdfca6))
* bust browser cache on favicon re-upload ([#1255](https://github.com/prebid/salesagent/issues/1255)) ([a50e9b9](https://github.com/prebid/salesagent/commit/a50e9b9a781a1ea69c8dfb851cd62f89528f6c29)), closes [#1254](https://github.com/prebid/salesagent/issues/1254)
* **ci:** [#1233](https://github.com/prebid/salesagent/issues/1233) prep — D9/D11 docs, remove requires_server tests, scorecard harden-runner ([#1478](https://github.com/prebid/salesagent/issues/1478)) ([fa1b4da](https://github.com/prebid/salesagent/commit/fa1b4daeeac5a70c75fa7c34739bd1de290d7412))
* **ci:** bump authlib 1.6.11 -&gt; 1.7.2 for PYSEC-2026-188 ([7399a77](https://github.com/prebid/salesagent/commit/7399a772dd28ef1005155ab66ea251a0aad62825))
* **ci:** bump uv 0.11.6 -&gt; 0.11.15 for GHSA-4gg8-gxpx-9rph ([#1375](https://github.com/prebid/salesagent/issues/1375)) ([e4e8b4d](https://github.com/prebid/salesagent/commit/e4e8b4d6804f1d6a616c206a014041bdcbf7cc05))
* **ci:** cache creative agent build with buildx GHA cache ([#1189](https://github.com/prebid/salesagent/issues/1189)) ([#1437](https://github.com/prebid/salesagent/issues/1437)) ([c1f0ab1](https://github.com/prebid/salesagent/commit/c1f0ab13cb11399940ec9d1e5d8a6462489105b5))
* **ci:** format compile_bdd.py and bump aiohttp 3.13.5 -&gt; 3.14.0 ([081d3e4](https://github.com/prebid/salesagent/commit/081d3e4d366368004b31e8f62d573295092356cd))
* **ci:** operational helper layering and guard completeness (PR 3-3 of [#1234](https://github.com/prebid/salesagent/issues/1234)) ([#1424](https://github.com/prebid/salesagent/issues/1424)) ([fa4221b](https://github.com/prebid/salesagent/commit/fa4221bc198f89f515d5cbe01aec5b681cea99de))
* **ci:** pass GITHUB_TOKEN to pinact to avoid anonymous rate limit ([#1344](https://github.com/prebid/salesagent/issues/1344)) ([5ec6b16](https://github.com/prebid/salesagent/commit/5ec6b1686e67cd07fd037b2be78d1867a5cc57cc))
* **ci:** tighten check_no_skip_tests and hook-count guard (Pattern 4, [#1234](https://github.com/prebid/salesagent/issues/1234)) ([#1460](https://github.com/prebid/salesagent/issues/1460)) ([7ecb77b](https://github.com/prebid/salesagent/commit/7ecb77b8f456f334c8e897ba4f420f58607332a1))
* correct GAM service account authorization instructions ([#1218](https://github.com/prebid/salesagent/issues/1218)) ([c2ce35e](https://github.com/prebid/salesagent/commit/c2ce35ee21ec2b47d39a484d431a82d64eadad47))
* **deps:** bump aiohttp + authlib for CVE-2026-34993 / PYSEC-2026-188 ([#1385](https://github.com/prebid/salesagent/issues/1385)) ([a54b906](https://github.com/prebid/salesagent/commit/a54b906495b405feca2507206a6e095ceb42d186))
* **deps:** bump mako, python-multipart, urllib3 for security audit ([#1298](https://github.com/prebid/salesagent/issues/1298)) ([a8e6bad](https://github.com/prebid/salesagent/commit/a8e6bad49d3f374f7b03e878316a5bf550f5b948))
* **docker:** patch base-image and supercronic CVEs blocking the release Trivy gate ([#1510](https://github.com/prebid/salesagent/issues/1510)) ([6bd96b1](https://github.com/prebid/salesagent/commit/6bd96b14075a16e6439a02bfa851d9f2d6f30916))
* error-handling cleanup — data loss bugs, silent catches, structural guard ([#1078](https://github.com/prebid/salesagent/issues/1078)) ([#1212](https://github.com/prebid/salesagent/issues/1212)) ([e5886aa](https://github.com/prebid/salesagent/commit/e5886aa7f75ebb2e407c3707b6936893c63b56a5))
* forward typed account in get_media_buy_delivery A2A skill ([#1438](https://github.com/prebid/salesagent/issues/1438)) ([2a1f557](https://github.com/prebid/salesagent/commit/2a1f557290948060b309e8144b2c2ca42d818c7f))
* GAM test-connection must not report success with no accessible network ([#1219](https://github.com/prebid/salesagent/issues/1219)) ([6bf9d6a](https://github.com/prebid/salesagent/commit/6bf9d6a4c844335fd72a62b322f2325f7f3fb11b))
* gh-[#1264](https://github.com/prebid/salesagent/issues/1264) memory-leak follow-ups and test-suite integrity ([#1334](https://github.com/prebid/salesagent/issues/1334)) ([b47f1b0](https://github.com/prebid/salesagent/commit/b47f1b004d45a401d3c13138b8f89102d0cc4c6a))
* implement empty BDD Given step bodies ([#1181](https://github.com/prebid/salesagent/issues/1181)) ([#1185](https://github.com/prebid/salesagent/issues/1185)) ([d0b472c](https://github.com/prebid/salesagent/commit/d0b472cb0dd89f1c6e59912aa14b380f5ac32963))
* lazy-loading inventory tree to prevent OOM on large GAM networks ([#1176](https://github.com/prebid/salesagent/issues/1176)) ([5c0e2c0](https://github.com/prebid/salesagent/commit/5c0e2c04521d835e3638349385a4c057bee5a545))
* link ObjectWorkflowMapping on auto-approve path before push notification ([#1378](https://github.com/prebid/salesagent/issues/1378)) ([#1461](https://github.com/prebid/salesagent/issues/1461)) ([cced480](https://github.com/prebid/salesagent/commit/cced480dde133d15b33f9d7baebc7000f4e48aa7))
* **mcp:** accept creative format relationship filters ([#1331](https://github.com/prebid/salesagent/issues/1331)) ([d8ff48d](https://github.com/prebid/salesagent/commit/d8ff48d8a9877eae5770d909cd8f412cc59817f5))
* **memory:** leak triage [#3](https://github.com/prebid/salesagent/issues/3) + [#5](https://github.com/prebid/salesagent/issues/5) + [#6](https://github.com/prebid/salesagent/issues/6) + sibling reapers (4 fixes) ([#1264](https://github.com/prebid/salesagent/issues/1264)) ([b57e27d](https://github.com/prebid/salesagent/commit/b57e27dc84113142577e35d3e7c8555bdb6ef84f))
* move app venv to /opt/venv to stop stale compose overlays ([#1310](https://github.com/prebid/salesagent/issues/1310)) ([#1488](https://github.com/prebid/salesagent/issues/1488)) ([6cd14e6](https://github.com/prebid/salesagent/commit/6cd14e6b24c13a7f62af3c3eb29e6520d68bd921))
* normalize domains in property filtering to handle www/m subdomains ([#1207](https://github.com/prebid/salesagent/issues/1207)) ([76701c1](https://github.com/prebid/salesagent/commit/76701c181e3645064d8de775d9511ba93c560ae2))
* push held-back creatives to GAM after creative approval ([#1038](https://github.com/prebid/salesagent/issues/1038)) ([#1337](https://github.com/prebid/salesagent/issues/1337)) ([04c3af5](https://github.com/prebid/salesagent/commit/04c3af5a9792a5694424038dc107232ee319ae8e))
* remove invoice_recipient from UpdateMediaBuyRequest ([717f5a7](https://github.com/prebid/salesagent/commit/717f5a767073f2b7cc69a8748274668b8cd26547))
* replace broken adcontextprotocol.org auth setup guide link ([#1252](https://github.com/prebid/salesagent/issues/1252)) ([#1253](https://github.com/prebid/salesagent/issues/1253)) ([beeff5c](https://github.com/prebid/salesagent/commit/beeff5ca3f8ac0dcbac9a6b5abd43b9bc691df24))
* restore AdCPValidationError import lost in merge auto-resolution ([af39e87](https://github.com/prebid/salesagent/commit/af39e8739fed704f6b63681ded4c6e76b242e2a9))
* **schema:** align GetProductsRequest push notification config ([#1393](https://github.com/prebid/salesagent/issues/1393)) ([7cb7e00](https://github.com/prebid/salesagent/commit/7cb7e00bb42325c7b88034a5f8fa953045e3543c))
* serialize push_notification_config with mode='json' at MCP/A2A transport boundaries ([#1464](https://github.com/prebid/salesagent/issues/1464)) ([31dd6b4](https://github.com/prebid/salesagent/commit/31dd6b49bbb8319231dee5266e0d5389d650637b)), closes [#1377](https://github.com/prebid/salesagent/issues/1377)
* strengthen 131 weak BDD Then step assertions with production-value checks ([78be790](https://github.com/prebid/salesagent/commit/78be790e373b80e292f94f44a250be9592b44601))
* **test-harness:** implement MediaBuyCreateEnv's missing setup helpers ([#1382](https://github.com/prebid/salesagent/issues/1382)) ([ac1e97a](https://github.com/prebid/salesagent/commit/ac1e97aaef1dff1c7131cb94b479b0e1ae04db1b))
* **test:** read step files as UTF-8 in bdd-no-direct-call-impl guard ([#1431](https://github.com/prebid/salesagent/issues/1431)) ([246d85c](https://github.com/prebid/salesagent/commit/246d85cfebff04345f1687d3b993593fa23e60cb))
* **tests:** remove stale strict xfails on get-products schema drift ([#1336](https://github.com/prebid/salesagent/issues/1336)) ([8aebd75](https://github.com/prebid/salesagent/commit/8aebd755d0d4799b8905074b0511ae8350ab3386))
* use shared _get_error_message() instead of str(error).lower() in uc004 (wdge) ([1629369](https://github.com/prebid/salesagent/commit/16293695580a6095b14700709d692f142ac6bd90))
* wrap account dict in AccountReference and normalise list-form assignments in sync_creatives ([#1251](https://github.com/prebid/salesagent/issues/1251)) ([14dbefd](https://github.com/prebid/salesagent/commit/14dbefdda32108cc062e16eea4b519a5ae55fa99))


### Code Refactoring

* add _require/_require_error helpers + guard ctx['error'] subscripts in BDD Then steps (qlsx-a) ([bbbcda5](https://github.com/prebid/salesagent/commit/bbbcda5e8a281aa407f494b10b9e1bded031d915))
* consolidate account reference coercion ([#1439](https://github.com/prebid/salesagent/issues/1439)) ([aa02c54](https://github.com/prebid/salesagent/commit/aa02c54fc1717651ac35e797d313137d44d489c5))
* extract _assert_exponential_backoff helper in uc004_delivery (vpgh) ([d2f1474](https://github.com/prebid/salesagent/commit/d2f14740f23405d47d067a10e8c45aa9d73fdc8c))
* extract _assert_format_check_outcome helper in uc006_sync_creatives (ftmy) ([c5ef5c1](https://github.com/prebid/salesagent/commit/c5ef5c19e357aaa81f83476302d9b5a7f914e6d7))
* extract _get_assignment_from_db helper in uc006_sync_creatives (spug) ([9c2fc60](https://github.com/prebid/salesagent/commit/9c2fc60caae3d46fd91ed16748f78ef185d9bdb6))
* extract shared helpers in property discovery service ([#1206](https://github.com/prebid/salesagent/issues/1206)) ([426fd97](https://github.com/prebid/salesagent/commit/426fd97e8634ffa9c5e4a6da011cebcd91d421eb))
* move billing policy and approval mode to tenant configuration ([#1184](https://github.com/prebid/salesagent/issues/1184)) ([#1186](https://github.com/prebid/salesagent/issues/1186)) ([5ef141a](https://github.com/prebid/salesagent/commit/5ef141aaf37b0258a2d5768be93101c2e56b043d))
* move then_webhook_notification to uc002 domain step file (aya0) ([c7a1527](https://github.com/prebid/salesagent/commit/c7a1527bad3f48fd62fcf92ca997dd103759940d))
* relocate pre-commit hooks to appropriate layers (PR 4 of [#1234](https://github.com/prebid/salesagent/issues/1234)) ([#1390](https://github.com/prebid/salesagent/issues/1390)) ([afbe8e8](https://github.com/prebid/salesagent/commit/afbe8e8a5c9c350969ff61d466d9507fd8d2c478))
* replace 6 SUSPECT auth_setup_mode tests with endpoint-level coverage ([c05aa70](https://github.com/prebid/salesagent/commit/c05aa707fbe8112f5e9ee5c7f37983f8de93fcc8))
* replace SUSPECT auth_setup_mode tests with endpoint-level coverage ([f4aa3ad](https://github.com/prebid/salesagent/commit/f4aa3adcc15b30c89b45e7df640c7131bc1f3067))
* **test:** adopt iter_call_expressions in architecture guards (Pattern 1b, [#1234](https://github.com/prebid/salesagent/issues/1234)) ([#1457](https://github.com/prebid/salesagent/issues/1457)) ([25472b7](https://github.com/prebid/salesagent/commit/25472b787491758728811292e66d74b7670b37a9))


### Documentation

* **adcp:** correct AdCP spec version citations to introduction tags ([#1356](https://github.com/prebid/salesagent/issues/1356)) ([84db058](https://github.com/prebid/salesagent/commit/84db058a54944ab6a24184246cba3ecc4ba5becc))
* add 2.0.0 release notes and establish docs/releases convention ([#1444](https://github.com/prebid/salesagent/issues/1444)) ([4039fdc](https://github.com/prebid/salesagent/commit/4039fdc28a30657bd4b4729fc0adbbdd2676bd49))
* document Code Quality path scope mirroring CodeQL ([#1422](https://github.com/prebid/salesagent/issues/1422)) ([#1491](https://github.com/prebid/salesagent/issues/1491)) ([260e8d6](https://github.com/prebid/salesagent/commit/260e8d6b28fac811037fe1c6c890a4a1798cb325))

## [1.7.0](https://github.com/prebid/salesagent/compare/v1.6.0...v1.7.0) (2026-04-09)


### Features

* Account management, adcp 3.10 migration, and BDD test infrastructure ([#1170](https://github.com/prebid/salesagent/issues/1170)) ([ccf91eb](https://github.com/prebid/salesagent/commit/ccf91eb933466598a7532cd24542e18df4236f0f))
* introduce BDD behavioral test suite (delivery metrics, creative formats) ([#1146](https://github.com/prebid/salesagent/issues/1146)) ([7f0d45a](https://github.com/prebid/salesagent/commit/7f0d45a4e7eb5beeb02657c66e69d5365e3e5a31))
* universal request normalization for AdCP backward compatibility ([#1175](https://github.com/prebid/salesagent/issues/1175)) ([1ad11b6](https://github.com/prebid/salesagent/commit/1ad11b67a8c42cd0aaada1f3924fee1cd0a4be3d))


### Bug Fixes

* add missing AdCP spec fields to UpdateMediaBuyRequest and correct e2e assertions ([#1152](https://github.com/prebid/salesagent/issues/1152)) ([e9a7a67](https://github.com/prebid/salesagent/commit/e9a7a674ba7b224f7c3f1ff24098cf320cdd586f))
* apply SSRF protection to signals agent URL ingestion (F-04) ([c18ac11](https://github.com/prebid/salesagent/commit/c18ac111b09f8078a69d3df7ea0805a189d1c94f))
* ci e2e port allocation and setting | crypto package update ([#1188](https://github.com/prebid/salesagent/issues/1188)) ([e48edda](https://github.com/prebid/salesagent/commit/e48edda516e39a07433ed464d05c4177af8ec3c8))
* enforce update budget guardrails and preserve currency in media … ([#1140](https://github.com/prebid/salesagent/issues/1140)) ([1e1aa6d](https://github.com/prebid/salesagent/commit/1e1aa6d03bcdfdc07baabc4c5c0656d0d3d8cfd7))
* harden login redirect validation and test-auth gate (F-06, F-02) ([#1141](https://github.com/prebid/salesagent/issues/1141)) ([cd56496](https://github.com/prebid/salesagent/commit/cd56496bb594c96a9c5082fc3544fe3d0850780b))
* raise on anomalous empty format responses instead of silent return [] ([#1167](https://github.com/prebid/salesagent/issues/1167)) ([149f58b](https://github.com/prebid/salesagent/commit/149f58b819d1f99bbaa61a9d50c9dcf8353547eb))
* replace dict subscript with attribute access on FormatId objects ([#1166](https://github.com/prebid/salesagent/issues/1166)) ([80c5776](https://github.com/prebid/salesagent/commit/80c577631164757a49f871a7be145bbbf23c2759))
* require authenticated principal for task management tools ([#1139](https://github.com/prebid/salesagent/issues/1139)) ([ff1006d](https://github.com/prebid/salesagent/commit/ff1006ddc9f967b7bf745a390465198b40ed29a2))
* resolve CI failures on PR [#1143](https://github.com/prebid/salesagent/issues/1143) ([5c5f34f](https://github.com/prebid/salesagent/commit/5c5f34f0f93e473817ac7e936e00dc851b985ff1))
* use request.script_root for dynamic URL prefixing ([#1160](https://github.com/prebid/salesagent/issues/1160)) ([0b304ed](https://github.com/prebid/salesagent/commit/0b304ed589c7e7a01cabb21a84e4479ad1869db9))
* video/display format template appears unselected after saving product ([#1168](https://github.com/prebid/salesagent/issues/1168)) ([9e395c5](https://github.com/prebid/salesagent/commit/9e395c5dc2b8eb800483a2dc18bc533fe040452e))


### Performance Improvements

* **ci:** parallelize integration tests + local mock creative agent ([#1148](https://github.com/prebid/salesagent/issues/1148)) ([9c65617](https://github.com/prebid/salesagent/commit/9c6561776b78d19a0670bc8a0edf93a518ae142b))


### Code Refactoring

* AdapterConfigRepository + GAM service account auth consolidation ([#1171](https://github.com/prebid/salesagent/issues/1171)) ([5e89166](https://github.com/prebid/salesagent/commit/5e891667d0eb8a332dd70131fd16429d55925179))


### Documentation

* add architecture patterns reference for contributors ([#1145](https://github.com/prebid/salesagent/issues/1145)) ([2d61ea1](https://github.com/prebid/salesagent/commit/2d61ea1133b24eb66f0e8ae8bb319827cf7c2c4e))

## [1.6.0](https://github.com/prebid/salesagent/compare/v1.5.0...v1.6.0) (2026-03-19)


### Features

* consolidate security-sensitive code — SSRF protection and OAuth normalization ([#1125](https://github.com/prebid/salesagent/issues/1125)) ([a683f86](https://github.com/prebid/salesagent/commit/a683f8693aecb37c69285606ffa177eb0043875b))


### Bug Fixes

* coerce AnyUrl to str before passing to yarl.URL() ([#1106](https://github.com/prebid/salesagent/issues/1106)) ([#1118](https://github.com/prebid/salesagent/issues/1118)) ([641ee9e](https://github.com/prebid/salesagent/commit/641ee9e10b529bf1cfcdf6e571fe1d68b48aa2fa))
* creative agent TextContent fallback for adcp SDK 3.6.0 ([#1135](https://github.com/prebid/salesagent/issues/1135)) ([d83ed14](https://github.com/prebid/salesagent/commit/d83ed14dfac25828d5d46eb872a930d25bacc194))
* normalize admin UI to canonical /admin routes ([0283124](https://github.com/prebid/salesagent/commit/02831240a2f286b33ca86e5def8771cfdbb617e4))
* persist platform_line_item_ids in execute_approved_media_buy ([#1126](https://github.com/prebid/salesagent/issues/1126)) ([6a9776d](https://github.com/prebid/salesagent/commit/6a9776d1f8cd647f1b6b054dd6314746b1da95a0))
* remove unauthenticated /init-api-key endpoint and harden control-plane auth ([#1103](https://github.com/prebid/salesagent/issues/1103)) ([3a336ef](https://github.com/prebid/salesagent/commit/3a336efb412465f5c345cc87bf020b4118381f31))
* resolve forked Alembic migration graph and prevent recurrence ([#1144](https://github.com/prebid/salesagent/issues/1144)) ([a4cd866](https://github.com/prebid/salesagent/commit/a4cd8666f3e33bc5ad8ab4cb906af722c2c99917))
* restore pre-[#1066](https://github.com/prebid/salesagent/issues/1066) admin routes via flask fallback mount ([4b919f3](https://github.com/prebid/salesagent/commit/4b919f3b95e4cf2757f8f5e92ddf822fcb506e5e))
* Skip format validation when creative agent returns no formats ([#1137](https://github.com/prebid/salesagent/issues/1137)) ([1173473](https://github.com/prebid/salesagent/commit/1173473c6dcdcf17f9a52530d984165752dff5da))


### Code Refactoring

* complete delivery schema extraction from _base.py ([#1121](https://github.com/prebid/salesagent/issues/1121)) ([46624e9](https://github.com/prebid/salesagent/commit/46624e99508b377bc3b9f33b3181c8b3f272c5d3))
* Eliminate get_db_session() from business logic — complete repository pattern adoption ([#1097](https://github.com/prebid/salesagent/issues/1097)) ([1965f1d](https://github.com/prebid/salesagent/commit/1965f1df3b0ce4719845db6ee2c40d17b6358ddc))
* extract shared delivery helpers and migrate all adapters ([#1124](https://github.com/prebid/salesagent/issues/1124)) ([e8a9b8a](https://github.com/prebid/salesagent/commit/e8a9b8a320a267d4b44899ce4b40a77db69f625e))

## [1.5.0](https://github.com/prebid/salesagent/compare/v1.4.0...v1.5.0) (2026-03-09)


### Features

* AdCP v3.6 upgrade — schema migration, auth hardening, repository pattern, multi-tenant isolation ([#1071](https://github.com/prebid/salesagent/issues/1071)) ([3398aab](https://github.com/prebid/salesagent/commit/3398aabf387447ccfbd20402703a60ff99f62bd5))
* Creative domain completion — v3.6 schema, auth hardening, error propagation, 3300+ tests ([#1080](https://github.com/prebid/salesagent/issues/1080)) ([0cbe97c](https://github.com/prebid/salesagent/commit/0cbe97cf33d240cb10d4388091c126fb541baf22))
* delivery domain completion + media buy test coverage (v3.6) ([#1081](https://github.com/prebid/salesagent/issues/1081)) ([46db70f](https://github.com/prebid/salesagent/commit/46db70fcc38cdec6d84d663fa7bfc547f4e86100))
* Error recovery classification and standard error vocabulary ([#1083](https://github.com/prebid/salesagent/issues/1083)) ([96ed70f](https://github.com/prebid/salesagent/commit/96ed70fa72e3b594693dd1f94dc0acb548750f9b))
* Product v3.6 completion — schema extraction, repository pattern, obligation test coverage ([#1082](https://github.com/prebid/salesagent/issues/1082)) ([90e1dfa](https://github.com/prebid/salesagent/commit/90e1dfad0c5809544be6375a29571077be8174ae))


### Bug Fixes

* resolve FormatId AttributeError crashing Add/Edit Product pages ([#1079](https://github.com/prebid/salesagent/issues/1079)) ([0b22f1e](https://github.com/prebid/salesagent/commit/0b22f1e4f54a219bd3e5cd54879c52872e9c468e))


### Code Refactoring

* FastAPI migration — unify MCP + A2A + Admin into single process ([#1066](https://github.com/prebid/salesagent/issues/1066)) ([7d2b1d9](https://github.com/prebid/salesagent/commit/7d2b1d9e05d30388c74259ec29bd03f24390e2e7))

## [1.4.0](https://github.com/prebid/salesagent/compare/v1.3.1...v1.4.0) (2026-02-27)


### Features

* Add Broadstreet Ads adapter with template support ([#1013](https://github.com/prebid/salesagent/issues/1013)) ([d7db92e](https://github.com/prebid/salesagent/commit/d7db92e75fd9b62f49647daf8f71728063a817a9))
* implement get_media_buys tool with delivery snapshots ([#1063](https://github.com/prebid/salesagent/issues/1063)) ([0ebcf93](https://github.com/prebid/salesagent/commit/0ebcf935abe48ed782a859daacb74d9f5e4404a7))
* Support AdCP v3 structured geo targeting ([#1006](https://github.com/prebid/salesagent/issues/1006)) ([#1024](https://github.com/prebid/salesagent/issues/1024)) ([ec3939a](https://github.com/prebid/salesagent/commit/ec3939af437687903fdb5272202b66961f7e5389))


### Bug Fixes

* Add root-level URL fallback for simple creatives ([843ab76](https://github.com/prebid/salesagent/commit/843ab761fb7254f4c3497907805eb3ad6670ccce))
* bump googleads to 49.0.0 and remove GAM_API_VERSION constant ([#1070](https://github.com/prebid/salesagent/issues/1070)) ([f6ce2a9](https://github.com/prebid/salesagent/commit/f6ce2a94bb7750d413d6d293fe163a14480129cf))
* handle FormatId objects in format validation during media buy creation ([3e9dcaf](https://github.com/prebid/salesagent/commit/3e9dcaf48ceff522453e00f28367250c3237629a))
* improve test harness stability and add real GAM e2e tests ([#1062](https://github.com/prebid/salesagent/issues/1062)) ([52dc231](https://github.com/prebid/salesagent/commit/52dc2310410879ad1d8a5962951a7ebd872245d9))
* propagate delivery_type in GAM products_map for correct line item type selection ([#1058](https://github.com/prebid/salesagent/issues/1058)) ([ff36add](https://github.com/prebid/salesagent/commit/ff36add62ffa59a32db62b7248eb1356cf4b4ce4))
* resolve property_ids/property_tags authorization in property discovery ([#1054](https://github.com/prebid/salesagent/issues/1054)) ([a188b6a](https://github.com/prebid/salesagent/commit/a188b6aaff9f211e186bf6c1b0fd29a2eb14fd5a))
* Unify creative URL extraction and update GAM macro mappings ([56cbc6a](https://github.com/prebid/salesagent/commit/56cbc6a2b335f90fe93f32ba5e830901e335621d))
* Unify creative URL extraction and update GAM macro mappings ([70b04e2](https://github.com/prebid/salesagent/commit/70b04e2e18a266ff94cb0ca9cf46377b6c1f326f))
* Update vulnerable dependencies (cryptography, pillow) ([4ba6c61](https://github.com/prebid/salesagent/commit/4ba6c612a582a81edb421902cce787ede53a41f5))
* use attribute access for FormatId in format validation during media buy creation ([502f978](https://github.com/prebid/salesagent/commit/502f97838c3c8f17b6a84ed742c6cbe7dabea02f)), closes [#1019](https://github.com/prebid/salesagent/issues/1019)


### Code Refactoring

* eliminate model_dump antipatterns and migrate to adcp library base classes ([#1051](https://github.com/prebid/salesagent/issues/1051)) ([5e6815f](https://github.com/prebid/salesagent/commit/5e6815f53f5ab0fb115b3cd2e88c8a69ab770991))
* enforce typed model boundaries across serialization and data flow ([#1044](https://github.com/prebid/salesagent/issues/1044)) ([c412ce9](https://github.com/prebid/salesagent/commit/c412ce9e0cd46852511b153f99f43aade759678a))

## [1.3.1](https://github.com/prebid/salesagent/compare/v1.3.0...v1.3.1) (2026-02-06)


### Bug Fixes

* Convert FormatId dicts to objects for GAM creative placeholders ([#1016](https://github.com/prebid/salesagent/issues/1016)) ([0a6f2a2](https://github.com/prebid/salesagent/commit/0a6f2a20d7a7ebad01cf4e3f19a58aaaa43d7f89))

## [1.3.0](https://github.com/prebid/salesagent/compare/v1.2.0...v1.3.0) (2026-02-04)


### Features

* Add schema-driven adapter configuration ([#1007](https://github.com/prebid/salesagent/issues/1007)) ([e6324b6](https://github.com/prebid/salesagent/commit/e6324b6d4ebd1d7ce97ad012312d94a441ffc4d9))
* Display version in tenant landing page footer ([27780c5](https://github.com/prebid/salesagent/commit/27780c517cf63bb1d9404ae59f29287a7a67e39f))
* Display version in tenant landing page footer ([37015e6](https://github.com/prebid/salesagent/commit/37015e62be09e31bac0d8505f9310c2bfd48ab2a))


### Bug Fixes

* Add audit logging for get_products, update_media_buy, and update_performance_index ([9dfd39b](https://github.com/prebid/salesagent/commit/9dfd39b26e7838f89fd7f24569a12b73aa79a530))
* Add audit logging for get_products, update_media_buy, and update_performance_index ([d563dc8](https://github.com/prebid/salesagent/commit/d563dc8dc354cc412475410d583a8dcaddf6151a))
* Correct comment to match actual implementation (starts with, not contains) ([666f889](https://github.com/prebid/salesagent/commit/666f889a543cdf9f7623af6f0d041b5dff9d1644))
* Improve GAM creative-to-line-item matching for flexible naming templates ([126f0dd](https://github.com/prebid/salesagent/commit/126f0dd4ba2f61df47295f9eb09c61f24fc9efe1))
* Improve GAM creative-to-line-item matching for flexible naming templates ([7d85208](https://github.com/prebid/salesagent/commit/7d85208fb50378b8d654fb7256158ac11a9083cb))
* more tests ([88b0347](https://github.com/prebid/salesagent/commit/88b0347a155784b501ce03552ff1b736690f4e80))
* mypy ([0aeb111](https://github.com/prebid/salesagent/commit/0aeb111ceb25e3ba120bfbf0b40c4c6c3c461f4d))
* preserve format dimensions during media buy approval ([1bdc4a7](https://github.com/prebid/salesagent/commit/1bdc4a7fa0f6bd55748f4d57e1f9974edd5f6276))
* preserve format dimensions during media buy approval ([dc2429e](https://github.com/prebid/salesagent/commit/dc2429ed3b6d3e29e30b30fae6b9ac8b38d22444))
* Preserve signup flow state through OAuth redirect ([7e63052](https://github.com/prebid/salesagent/commit/7e63052fffad9b5a9b9e9d865073bb347f5febd6))
* Preserve signup flow state through OAuth redirect ([735211d](https://github.com/prebid/salesagent/commit/735211d2783bba2aff995e327f0cfea20ddce50b))
* reset tests to main ([03e32db](https://github.com/prebid/salesagent/commit/03e32db5eb97cb2c9791ba3fd555e686ad56608d))
* tests ([491e21e](https://github.com/prebid/salesagent/commit/491e21ea02e9f733773d48bf3bbb7ecb21212f3f))
* Update organization and repository names in ipr sig workflow ([3217152](https://github.com/prebid/salesagent/commit/32171525fd495394c28c2ba3bbb70122c68b55d6))
* Use dynamic dates in GAM pricing restriction tests ([bef48d1](https://github.com/prebid/salesagent/commit/bef48d1fdd4674529656f6ae2a577f89e9d739f9))
* Use dynamic dates in pricing integration tests ([a89dc8a](https://github.com/prebid/salesagent/commit/a89dc8ad7477e2ceb6a65750206f925060e571d1))


### Documentation

* Add PR naming guideline to CLAUDE.md ([34a87be](https://github.com/prebid/salesagent/commit/34a87be7d7104b54ff3e5570bffb4cf918156758))

## [1.2.0](https://github.com/prebid/salesagent/compare/v1.1.0...v1.2.0) (2026-01-29)


### Features

* Add get_adcp_capabilities tool for AdCP v3 compliance ([#973](https://github.com/prebid/salesagent/issues/973)) ([407a495](https://github.com/prebid/salesagent/commit/407a49550ea2a68d33429db05aafa10bc31c2369))


### Bug Fixes

* ipr policy should point to prebid.org ([1fad905](https://github.com/prebid/salesagent/commit/1fad905b2888b8e2cc023c541b3bd1fdc464d18f))
* Remove unnecessary trafficker_id requirement from GAM creatives_manager ([#975](https://github.com/prebid/salesagent/issues/975)) ([87fad8a](https://github.com/prebid/salesagent/commit/87fad8a9208fd1a64ff3e50822a99420e34552b7))


### Documentation

* fix repo loc ([03ffce8](https://github.com/prebid/salesagent/commit/03ffce8d5dcae6e43542ed9dc62890cb9787f4c6))

## [1.1.0](https://github.com/prebid/salesagent/compare/v1.0.0...v1.1.0) (2026-01-26)


### Features

* Add dry_run mode support for create/update media buy operations ([#970](https://github.com/prebid/salesagent/issues/970)) ([e9aac61](https://github.com/prebid/salesagent/commit/e9aac61b0cf08c1861d2b287853737cd68475dd2))


### Bug Fixes

* Add v2.x backward compatibility for pricing_options and clean up production logs ([#971](https://github.com/prebid/salesagent/issues/971)) ([0992131](https://github.com/prebid/salesagent/commit/0992131a5ccbd7b93a66409a262d20aeeb83ce28))

## [1.0.0](https://github.com/prebid/salesagent/compare/v0.9.3...v1.0.0) (2026-01-26)


### ⚠ BREAKING CHANGES

* This updates the AdCP library dependency from 2.14.0 to 3.0.0.

### Features

* Migrate to AdCP 3.0.0 library ([#968](https://github.com/prebid/salesagent/issues/968)) ([e4b31b2](https://github.com/prebid/salesagent/commit/e4b31b2ee2747db86c6d8dc352e58f0491d498ee))

## [0.9.3](https://github.com/prebid/salesagent/compare/v0.9.2...v0.9.3) (2026-01-25)


### Bug Fixes

* Handle product.format_ids as dicts in creative validation ([#965](https://github.com/prebid/salesagent/issues/965)) ([1c760e6](https://github.com/prebid/salesagent/commit/1c760e68c43a975505555214c7357f570c0df572))
* ignore url not configured when use mock adapters ([#943](https://github.com/prebid/salesagent/issues/943)) ([7f55e02](https://github.com/prebid/salesagent/commit/7f55e021d9bc53273c55b9394a4173a81fd62e69))

## [0.9.2](https://github.com/prebid/salesagent/compare/v0.9.1...v0.9.2) (2026-01-22)


### Bug Fixes

* Construct FormatId from DB creative's agent_url and format columns ([#961](https://github.com/prebid/salesagent/issues/961)) ([b22dbff](https://github.com/prebid/salesagent/commit/b22dbffe619a835231624fd5c3d751406c8cc5ff))

## [0.9.1](https://github.com/prebid/salesagent/compare/v0.9.0...v0.9.1) (2026-01-19)


### Bug Fixes

* Sync custom targeting keys to adapter_config during inventory sync ([fa187f9](https://github.com/prebid/salesagent/commit/fa187f9c4689b256df0b12bd25b4552832de99a9))
* Sync custom targeting keys to adapter_config during inventory sync ([d49badc](https://github.com/prebid/salesagent/commit/d49badc385de4377698ad58a76fa2751ee1621ed))

## [0.9.0](https://github.com/prebid/salesagent/compare/v0.8.0...v0.9.0) (2026-01-16)


### Features

* Add role name fallback for tracker detection and fix REDIRECT_URL macro ([4054133](https://github.com/prebid/salesagent/commit/405413384895081ad7f8d10d02680e04f14aa322))
* Add tracker_redirect support with REDIRECTION_URL macro ([6b34831](https://github.com/prebid/salesagent/commit/6b348318df29e0c856886a56097c2daa75c85d06))
* Add tracking pixel macro substitution for GAM adapter ([a3dd2d1](https://github.com/prebid/salesagent/commit/a3dd2d1d77146bb8d7b5edacf683c5f82c729e46))


### Bug Fixes

* Add isinstance check for list before append in creative_helpers ([8b42656](https://github.com/prebid/salesagent/commit/8b4265681c879059f790304b5ced1e105f121278))
* Improve click tracker and native creative tracking handling ([ade8de4](https://github.com/prebid/salesagent/commit/ade8de43cbcebab42d4109206e28e24b8506c054))
* Pass tenant_gemini_key as keyword argument to build_order_name_context ([5f4f1f1](https://github.com/prebid/salesagent/commit/5f4f1f1d9ba353b989370482b49674ccd04c173c))
* Restore click tracking URL support via destinationUrl ([c3eeab7](https://github.com/prebid/salesagent/commit/c3eeab7bf0c76f6470bdf0d497d530fdc78e29db))

## [0.8.0](https://github.com/prebid/salesagent/compare/v0.7.0...v0.8.0) (2026-01-14)


### Features

* update to adcp 2.18.0 with new assets field support ([6d19499](https://github.com/prebid/salesagent/commit/6d1949929b24f35299bd6ef60f73626fc9e10e55))
* update to adcp 2.18.0 with new assets field support ([4c94434](https://github.com/prebid/salesagent/commit/4c944340338ca0d12b1942e7bebf82d559670ec2))


### Bug Fixes

* Accept Authorization: Bearer header for MCP authentication ([#948](https://github.com/prebid/salesagent/issues/948)) ([a1ae3ff](https://github.com/prebid/salesagent/commit/a1ae3ffd6704a0dbf670964f021f305bb44be8b0))
* Fix CI test failures and security vulnerabilities ([f1e4c40](https://github.com/prebid/salesagent/commit/f1e4c40a172dbaddf74b951bf12052ddd7a0daff))
* Improve onboarding experience and resolve first-run issues ([#946](https://github.com/prebid/salesagent/issues/946)) ([e803e85](https://github.com/prebid/salesagent/commit/e803e8521d7cc3b6a40a0a359bfee0fb26e278e5))
* resolve mypy type errors for adcp 2.18.0 format assets ([7d0a021](https://github.com/prebid/salesagent/commit/7d0a0214cfe14aad667be0663e066fae3a1fb731))
* Update adcp to 2.18.0 for assets field support ([9693fcc](https://github.com/prebid/salesagent/commit/9693fccf5a56cde40e07045315b5cdf238bde0ae))
* Update adcp to 2.18.0 for assets field support ([ebfb27d](https://github.com/prebid/salesagent/commit/ebfb27dfdfc2586def28c43313bc5084cb89ede3))
* update tests for adcp 2.18.0 compatibility ([0a60085](https://github.com/prebid/salesagent/commit/0a60085e7c3bf402e008ed7c1c707da7c043bd66))
* update urllib3 and werkzeug to fix security vulnerabilities ([9490db8](https://github.com/prebid/salesagent/commit/9490db82b9cb369b31d7ed0af0ea9d8a2b6cf6df))
* use dynamic adcp version in e2e tests instead of hardcoded 2.5.0 ([ecee6f2](https://github.com/prebid/salesagent/commit/ecee6f297c47be85a348620e2f642e22ab619525))


### Code Refactoring

* rename asset_req to asset_spec for clarity ([f15c9ea](https://github.com/prebid/salesagent/commit/f15c9ea944ff9c80969909620ddf8ae82657207a))


### Documentation

* clarify that repeatable groups were never supported in asset extraction ([dbee49e](https://github.com/prebid/salesagent/commit/dbee49ef5d847d90127fe90f026dc5fe9e60f9ca))

## [0.7.0](https://github.com/prebid/salesagent/compare/v0.6.0...v0.7.0) (2026-01-08)


### Features

* Add tenant-configurable favicon support ([#940](https://github.com/prebid/salesagent/issues/940)) ([f8b1696](https://github.com/prebid/salesagent/commit/f8b1696f2939314d6c3973eed1a7b66108b5ebc1))


### Bug Fixes

* a2a bugs with media buy and media buy delivery ([c5325b9](https://github.com/prebid/salesagent/commit/c5325b9982f4d3afa1559542cac8e4a023834fba))
* a2a bugs with media buy and media buy delivery ([ea98357](https://github.com/prebid/salesagent/commit/ea98357d30e6ded327cc0eda8ed8ea4d2c91aaa5))
* Add security audit to CI and upgrade fastmcp ([#941](https://github.com/prebid/salesagent/issues/941)) ([ec592ed](https://github.com/prebid/salesagent/commit/ec592edf3789b7e3b92a7060ca89e29d1721dfab))
* Include empty pricing_options in serialization for anonymous users ([#939](https://github.com/prebid/salesagent/issues/939)) ([4e57265](https://github.com/prebid/salesagent/commit/4e57265631d73258959dcb8021601d4346599ae9))
* Set default role to admin for SSO auto-provisioned users ([#937](https://github.com/prebid/salesagent/issues/937)) ([e64440c](https://github.com/prebid/salesagent/commit/e64440c2c5253ab9b387132403d5ab1ae66378b0))

## [0.6.0](https://github.com/prebid/salesagent/compare/v0.5.0...v0.6.0) (2026-01-05)


### Features

* Add GAM placement targeting for creative-level targeting (adcp[#208](https://github.com/prebid/salesagent/issues/208)) ([#915](https://github.com/prebid/salesagent/issues/915)) ([b2f9585](https://github.com/prebid/salesagent/commit/b2f9585660eee9098c26f22adcf49636e1472ca7))
* apply suggestions ([362513f](https://github.com/prebid/salesagent/commit/362513fdfdcae1323d48b3d3ec2076142c131c66))
* apply suggestions ([9b75990](https://github.com/prebid/salesagent/commit/9b759903506f7cd9b49be5de068b65e848351c28))
* improve e2e test for a2a push notification delivery v2 ([f9008b9](https://github.com/prebid/salesagent/commit/f9008b9ccb4e96fdcbaba93bc2234e2f2f1804c5))
* Make SSO optional for multi-tenant deployments ([#931](https://github.com/prebid/salesagent/issues/931)) ([8ac80a1](https://github.com/prebid/salesagent/commit/8ac80a143957dcf29e8b51457ec4f4e4cf44237d))
* migrate push notification sending for media_buy ([6fa4cda](https://github.com/prebid/salesagent/commit/6fa4cda0a587d7d4846f22641c5b6f44dab13298))
* undo unrelated changes ([9a7e45f](https://github.com/prebid/salesagent/commit/9a7e45f38f130b9de6efbb1b362dba2555ba4e62))
* update webhook delivery function to support both mcp and a2a payloads ([7f41d98](https://github.com/prebid/salesagent/commit/7f41d989ad254280b6cfd6c138352e4404242bff))
* update webhook delivery function to support both mcp and a2a payloads ([27b2eaa](https://github.com/prebid/salesagent/commit/27b2eaad01a7ad94939de710743f39bb79d2e61d))
* wip ([0713543](https://github.com/prebid/salesagent/commit/07135438371946932469d6676bc9bbd45add0acc))


### Bug Fixes

* adcp version; media buy status change; media buy delivery look up ([41dd1dc](https://github.com/prebid/salesagent/commit/41dd1dc5a9fae67020e106589d9471a5eb8705e6))
* Add Fly.io header middleware for proper HTTPS detection ([#920](https://github.com/prebid/salesagent/issues/920)) ([a115fc9](https://github.com/prebid/salesagent/commit/a115fc9f0e0f1a4f71385843ed80e074833b7482))
* Add multi-admin domain support for cross-domain OAuth ([#919](https://github.com/prebid/salesagent/issues/919)) ([f373ebb](https://github.com/prebid/salesagent/commit/f373ebb1350fe55798b270a9ad8155c905593e5f))
* Clear session before OAuth to prevent stale cookie conflicts ([#924](https://github.com/prebid/salesagent/issues/924)) ([addab84](https://github.com/prebid/salesagent/commit/addab84e7d3b280d3d157c416fb988d468b14d87))
* Correct middleware ordering for Fly.io header processing ([#921](https://github.com/prebid/salesagent/issues/921)) ([c4d373d](https://github.com/prebid/salesagent/commit/c4d373dcc04ccae7074e426f24997f2c4d5ab212))
* e2e webhook delivery check ([1599266](https://github.com/prebid/salesagent/commit/159926689db9a986ef3bb8ef55359a864b3cd3b9))
* Explicitly save session on OAuth redirect to persist state cookie ([#928](https://github.com/prebid/salesagent/issues/928)) ([e78ae67](https://github.com/prebid/salesagent/commit/e78ae67a1cd2f7638117a87f6a37823e678d2c8f))
* Fix list_creatives enum serialization and invalid creative count ([#930](https://github.com/prebid/salesagent/issues/930)) ([3d9c643](https://github.com/prebid/salesagent/commit/3d9c64368a8956f8acc7948201be1c55c31906a5))
* improve tests ([676690b](https://github.com/prebid/salesagent/commit/676690bf82ef3aa750e553e0e9f3a75933344ec1))
* integration test v2 ([756d6d4](https://github.com/prebid/salesagent/commit/756d6d4cf7381fd63c9acdd6a2721bc33ac3fbcf))
* integrations ([8050605](https://github.com/prebid/salesagent/commit/805060535f16c5fb3bf7ce3d5168fa91af27efff))
* link validator check for cyclic bugs ([91fe6f7](https://github.com/prebid/salesagent/commit/91fe6f70e8d7ee0919bc79f72657c8bd76b3ae02))
* mypy failures ([79de36d](https://github.com/prebid/salesagent/commit/79de36d4393aac56614e19b83a32a2963f028a24))
* Preserve tenant context on OAuth callback errors ([#918](https://github.com/prebid/salesagent/issues/918)) ([c82760b](https://github.com/prebid/salesagent/commit/c82760beddae4a9c4f376ae22395b680a2412466))
* Preserve X-Forwarded-Proto from Fly.io through nginx ([#922](https://github.com/prebid/salesagent/issues/922)) ([5eddd36](https://github.com/prebid/salesagent/commit/5eddd36dd2d2e118e47db9f1f810470f2bde89ab))
* Prevent redirect loop for super admins accessing /admin/ ([#929](https://github.com/prebid/salesagent/issues/929)) ([95d7cac](https://github.com/prebid/salesagent/commit/95d7cac07d98fe06b292f90de6a65f04689e8ab8))
* Restore deleted migration to fix Fly.io deploy ([#914](https://github.com/prebid/salesagent/issues/914)) ([2cfbccc](https://github.com/prebid/salesagent/commit/2cfbccce8a0a2850f30d22f73970b3642cc28f1a))
* Reuse unwrapped brand_manifest for policy checks ([#932](https://github.com/prebid/salesagent/issues/932)) ([#935](https://github.com/prebid/salesagent/issues/935)) ([03ba408](https://github.com/prebid/salesagent/commit/03ba40841de09a85656f1d17cc864348ab8836eb))
* Route multi-tenant subdomain requests to tenant-specific login ([#916](https://github.com/prebid/salesagent/issues/916)) ([c0152db](https://github.com/prebid/salesagent/commit/c0152dbce4d1965cf7f500e366cc5013092c6e87))
* Run database migrations automatically on docker compose up ([#933](https://github.com/prebid/salesagent/issues/933)) ([c5c73a8](https://github.com/prebid/salesagent/commit/c5c73a80f356ca5c149026938ffdd7ae6b515c94))
* run_all_tests ci ([3a1b1d2](https://github.com/prebid/salesagent/commit/3a1b1d2f05780ad8990d149073d8fb38c6838aa2))
* Show full values in Pydantic extra_forbidden errors ([#912](https://github.com/prebid/salesagent/issues/912)) ([165d985](https://github.com/prebid/salesagent/commit/165d985805edd5b35bdfbfec0768150f1b7a4696))
* Task and TaskStatusUpdate serializations ([a8e7792](https://github.com/prebid/salesagent/commit/a8e77926bfa5237e7dc2bdf74ba09d092bba7488))
* Use global OAuth as fallback, not setup mode for multi-tenant ([#917](https://github.com/prebid/salesagent/issues/917)) ([ef63349](https://github.com/prebid/salesagent/commit/ef63349191e0f8002d304db6f9feda92b8b0cbc4))


### Documentation

* Update Docker Compose documentation to reflect nginx proxy architecture ([#934](https://github.com/prebid/salesagent/issues/934)) ([5503768](https://github.com/prebid/salesagent/commit/55037689c4ed5e58bebf24e65710c2ae8e646349))

## [0.5.0](https://github.com/prebid/salesagent/compare/v0.4.1...v0.5.0) (2026-01-01)


### Features

* Add dynamic per-tenant OIDC/SSO authentication ([#903](https://github.com/prebid/salesagent/issues/903)) ([ed05a41](https://github.com/prebid/salesagent/commit/ed05a4131ea4fffa212ab1e72a243650d0a493b5))
* Add format template picker UI for AdCP 2.5 parameterized formats ([#782](https://github.com/prebid/salesagent/issues/782)) ([#882](https://github.com/prebid/salesagent/issues/882)) ([532657e](https://github.com/prebid/salesagent/commit/532657ec6b796f12d40a2c41860b67bc4c0fca62))
* Add vidium MCP server to local configuration ([#904](https://github.com/prebid/salesagent/issues/904)) ([ebcfdd1](https://github.com/prebid/salesagent/commit/ebcfdd134afd1e752c43248454203792409d4092))
* Convert advertising channel from single to multi-select ([#897](https://github.com/prebid/salesagent/issues/897)) ([a1aa8e4](https://github.com/prebid/salesagent/commit/a1aa8e42489726f610986d7b1822fe6cd4596968))
* Display sales agent version in agent card ([#902](https://github.com/prebid/salesagent/issues/902)) ([663702b](https://github.com/prebid/salesagent/commit/663702b3095e1b860b9bb20bf569148c993b0f35))
* Implement AI product ranking with simplified catalog ([#906](https://github.com/prebid/salesagent/issues/906)) ([d59e76b](https://github.com/prebid/salesagent/commit/d59e76b5f04cdf820118a84f41131e174fa0efda))
* Simplify user authorization with User records as primary auth method ([#907](https://github.com/prebid/salesagent/issues/907)) ([504b489](https://github.com/prebid/salesagent/commit/504b4897167cce98b05517787904cb3ffeeeaf12))


### Bug Fixes

* Simplify Docker Compose setup to fix mount errors ([#910](https://github.com/prebid/salesagent/issues/910)) ([723b0b2](https://github.com/prebid/salesagent/commit/723b0b2858a27cdd4747be733f2442ac6f7f08de))
* Single-tenant deployment and SSO configuration ([#908](https://github.com/prebid/salesagent/issues/908)) ([e725781](https://github.com/prebid/salesagent/commit/e7257818aa041577f328b1426384fc05df45f96e))
* src.core.format_spec_cache undefined ([#901](https://github.com/prebid/salesagent/issues/901)) ([e3e701c](https://github.com/prebid/salesagent/commit/e3e701c69339402802dd3e5741495047083a41cf))
* Update docs links and fix alembic migrations ([#911](https://github.com/prebid/salesagent/issues/911)) ([e498a43](https://github.com/prebid/salesagent/commit/e498a43139e243bfed91c5fb599ad8f59bd2be69))
* Use pull_request_target for PR title check on fork PRs ([#909](https://github.com/prebid/salesagent/issues/909)) ([bb9817d](https://github.com/prebid/salesagent/commit/bb9817dcdb95d890d79f364b40cff8cf395b3db9))


### Documentation

* Clarify SUPER_ADMIN_EMAILS is optional with per-tenant OIDC ([#905](https://github.com/prebid/salesagent/issues/905)) ([399b255](https://github.com/prebid/salesagent/commit/399b2550dec405a42b9c41f5491b7e9cb67a952d))

## [0.4.1](https://github.com/prebid/salesagent/compare/v0.4.0...v0.4.1) (2025-12-29)


### Documentation

* Add Fly Managed Postgres option to deployment guide ([#894](https://github.com/prebid/salesagent/issues/894)) ([6bf6ce9](https://github.com/prebid/salesagent/commit/6bf6ce91041b372de20513acdd6019b3096a46c1))
* Fix GCP Cloud Run deployment walkthrough ([#896](https://github.com/prebid/salesagent/issues/896)) ([10a9674](https://github.com/prebid/salesagent/commit/10a96743080a6767e1936d41da9cb7845b304f6c))

## [0.4.0](https://github.com/prebid/salesagent/compare/v0.3.0...v0.4.0) (2025-12-28)


### Features

* Add GAM currency detection and Budget Controls integration ([#887](https://github.com/prebid/salesagent/issues/887)) ([f7539e3](https://github.com/prebid/salesagent/commit/f7539e33d77d4fbe589301f9cb095b30a8298a5a))
* Consolidate Docker entrypoint to use Python directly ([#880](https://github.com/prebid/salesagent/issues/880)) ([a12b19d](https://github.com/prebid/salesagent/commit/a12b19dc7e39b0017fa4a7fd90941ff08eebdaf3))
* Default to production setup, make demo mode opt-in ([#883](https://github.com/prebid/salesagent/issues/883)) ([580bcfe](https://github.com/prebid/salesagent/commit/580bcfe90b655f702349c77631c1999355238b65))
* Restrict currency selection to GAM-supported currencies ([#890](https://github.com/prebid/salesagent/issues/890)) ([1076539](https://github.com/prebid/salesagent/commit/10765399d45d1a9705fee38f48ec8ccf76c01c95))


### Bug Fixes

* Only set SESSION_COOKIE_DOMAIN in multi-tenant mode ([#886](https://github.com/prebid/salesagent/issues/886)) ([dfbb577](https://github.com/prebid/salesagent/commit/dfbb577532ef30301613cd2ddf86f3519b483375))


### Code Refactoring

* Reorganize admin settings navigation and elevate publisher management ([#892](https://github.com/prebid/salesagent/issues/892)) ([2f5e9e6](https://github.com/prebid/salesagent/commit/2f5e9e6c638e7bbf0ceca1d9bd3b547b8406fa68))


### Documentation

* Reorganize documentation with automatic link checking ([#879](https://github.com/prebid/salesagent/issues/879)) ([a8f57a6](https://github.com/prebid/salesagent/commit/a8f57a65967214b483aa927603bfdd23341437f2))

## [0.3.0](https://github.com/prebid/salesagent/compare/v0.2.1...v0.3.0) (2025-12-26)


### Features

* Add Docker Hub as secondary container registry ([#878](https://github.com/prebid/salesagent/issues/878)) ([71e7d2f](https://github.com/prebid/salesagent/commit/71e7d2f286b84abe9b875908ffb3a29269731954))
* Enhance AdCP 2.5 creative rotation weight support with improved error handling ([#876](https://github.com/prebid/salesagent/issues/876)) ([d226b58](https://github.com/prebid/salesagent/commit/d226b58e6ad0ea0d694eaca601fe0011f65e2b0b))

## [0.2.1](https://github.com/prebid/salesagent/compare/v0.2.0...v0.2.1) (2025-12-25)


### Bug Fixes

* Use www-data user in nginx-simple.conf for Debian compatibility ([#874](https://github.com/prebid/salesagent/issues/874)) ([81f6e42](https://github.com/prebid/salesagent/commit/81f6e42c4ef239d085a36ca70185e05fe4beb508))

## [0.2.0](https://github.com/prebid/salesagent/compare/v0.1.0...v0.2.0) (2025-12-24)


### Features

* Improve Docker quickstart - ARM64 support, better docs, fail-fast validation ([#859](https://github.com/prebid/salesagent/issues/859)) ([ba3f81a](https://github.com/prebid/salesagent/commit/ba3f81a4e82010ad0d129269fea1086323829cb4))
* Improve single-tenant mode UX and Docker quickstart ([#868](https://github.com/prebid/salesagent/issues/868)) ([8559f8d](https://github.com/prebid/salesagent/commit/8559f8d4cb201f9bc83f744ea2660d9a832bb58a))
* Pydantic AI multi-provider integration with admin UI ([#860](https://github.com/prebid/salesagent/issues/860)) ([1ff0366](https://github.com/prebid/salesagent/commit/1ff03663fdc6514d74869fadc0601b3bd427b6d3))
* show access token directly in advertisers table ([#867](https://github.com/prebid/salesagent/issues/867)) ([ceac7b0](https://github.com/prebid/salesagent/commit/ceac7b070ec6098caa1a26dc58a908a94b484de8))


### Bug Fixes

* enforce tenant human_review_required for media buy approval ([#866](https://github.com/prebid/salesagent/issues/866)) ([92c562e](https://github.com/prebid/salesagent/commit/92c562e8ccd0680a0daf08851a63affa662e74ab))
* Fix/format ids type handling for the format_ids in the products table ([#864](https://github.com/prebid/salesagent/issues/864)) ([bd65beb](https://github.com/prebid/salesagent/commit/bd65beb8763f6ec0ca1af6333031b12fbee2e139))
* Update release-please to use manifest mode (v4 config) ([925a1b2](https://github.com/prebid/salesagent/commit/925a1b2c9bbfc7231049f6da13bed403d9ff13ca))


### Code Refactoring

* align schemas with AdCP library specifications ([#856](https://github.com/prebid/salesagent/issues/856)) ([3c60413](https://github.com/prebid/salesagent/commit/3c6041302cd6921ea3c26bdf960198b3c974d3ad))


### Documentation

* Add Conventional Commits guidance to CLAUDE.md ([4578eab](https://github.com/prebid/salesagent/commit/4578eabdf6f5511c8b0e26bd23a6f9268642e121))
* Add platform-specific deployment guides and Cloud SQL improvements ([#869](https://github.com/prebid/salesagent/issues/869)) ([38626f8](https://github.com/prebid/salesagent/commit/38626f891916c27adb4efd783ee74a23bc8ac86e))
* Update quickstart to use published Docker images ([#857](https://github.com/prebid/salesagent/issues/857)) ([435d6d2](https://github.com/prebid/salesagent/commit/435d6d287a55f3ebae057e5e47a045560bfe66fd))
* Update quickstart to use published Docker images ([#857](https://github.com/prebid/salesagent/issues/857)) ([#861](https://github.com/prebid/salesagent/issues/861)) ([7db5c94](https://github.com/prebid/salesagent/commit/7db5c94331c61d2945a419790e30f01df4cefd05))

## 0.1.0 (2025-12-20)


### ⚠ BREAKING CHANGES

* Media buy creation now FAILS when creatives are missing required fields (URL, dimensions) instead of silently skipping them.

### Features

* Add AdCP 2.5 extension to A2A agent card ([#783](https://github.com/prebid/salesagent/issues/783)) ([a979cb6](https://github.com/prebid/salesagent/commit/a979cb6741395113d5c9e2a79209c53f5e029f8f))
* add auth_header and timeout columns to creative_agents table ([#714](https://github.com/prebid/salesagent/issues/714)) ([64eecd8](https://github.com/prebid/salesagent/commit/64eecd834f0347aeee46b961c2f8730b37da207f))
* add background scheduler to auto-transition media buy statuses based on flight dates ([4af1343](https://github.com/prebid/salesagent/commit/4af13438cbc94f459880e983b9b402cfae621cb9))
* add background scheduler to auto-transition media buy statuses based on flight dates ([d6f8d78](https://github.com/prebid/salesagent/commit/d6f8d787303e3890422face75a406f167d345d60))
* Add brand manifest policy system for flexible product discovery ([#663](https://github.com/prebid/salesagent/issues/663)) ([1c00e1d](https://github.com/prebid/salesagent/commit/1c00e1da7a24bba3b64e20c6534523d336e7815b))
* Add brand manifest policy UI dropdown in Admin ([#726](https://github.com/prebid/salesagent/issues/726)) ([55d2414](https://github.com/prebid/salesagent/commit/55d24145e8641c59baf9fa93330822ebd697910f))
* add commitizen for automated version management ([#666](https://github.com/prebid/salesagent/issues/666)) ([4c49051](https://github.com/prebid/salesagent/commit/4c49051cdea309b2ef20fd5eeb28fd6e3f5890ce))
* Add creative format size filtering with inventory-based suggestions ([#690](https://github.com/prebid/salesagent/issues/690)) ([ced6466](https://github.com/prebid/salesagent/commit/ced64664ff225d1c9c0ca3dcbd5e3a6fc90e473d))
* add date range validation and testing for validation ([9706fd1](https://github.com/prebid/salesagent/commit/9706fd1f0f9d65dd26628cb82986d68595414508))
* Add hierarchical product picker with search and caching ([#707](https://github.com/prebid/salesagent/issues/707)) ([6a6c23d](https://github.com/prebid/salesagent/commit/6a6c23d0a194862f84af4052d9daa58fa2f02183))
* Add inventory profiles for reusable inventory configuration ([#722](https://github.com/prebid/salesagent/issues/722)) ([ceb2363](https://github.com/prebid/salesagent/commit/ceb2363ca7f1879bb3f467d302ee44905194d40d))
* Add manual delivery webhook trigger to admin UI ([f91d55e](https://github.com/prebid/salesagent/commit/f91d55eca789cd01f969eeca521349699bda6713))
* Add manual delivery webhook trigger to admin UI ([e95d6f4](https://github.com/prebid/salesagent/commit/e95d6f4a0b21011e16225104ecd3bc94ba521fe5))
* Add real-time custom targeting values endpoint and visual selector widget ([#678](https://github.com/prebid/salesagent/issues/678)) ([ebd89b9](https://github.com/prebid/salesagent/commit/ebd89b97868e9477ae624010304b417bd5b8d55f))
* Add signals agent registry with unified MCP client ([#621](https://github.com/prebid/salesagent/issues/621)) ([9a15431](https://github.com/prebid/salesagent/commit/9a15431f2a36663e93de4d2a94dcc7f7aef954c6))
* alphabetize targeting keys/values and show display names ([#687](https://github.com/prebid/salesagent/issues/687)) ([c6be06d](https://github.com/prebid/salesagent/commit/c6be06d045bf4a4ff8063044827ef0006c9525dd))
* Auto-download AdCP schemas on workspace startup ([#616](https://github.com/prebid/salesagent/issues/616)) ([94c3876](https://github.com/prebid/salesagent/commit/94c3876ae67bc0759ef823d43e4028d765d28cf1))
* calculate clicks and ctr ([ebe7d66](https://github.com/prebid/salesagent/commit/ebe7d66290a9f5cecff0be783c2d2ff3c376426a))
* enforce strict AdCP v1 spec compliance for Creative model (BREAKING CHANGE) ([#706](https://github.com/prebid/salesagent/issues/706)) ([ff1cbc4](https://github.com/prebid/salesagent/commit/ff1cbc4732e5038b0493cfc90d1e2964de034707))
* improve product workflow - always show formats and descriptive targeting values ([#688](https://github.com/prebid/salesagent/issues/688)) ([4530f25](https://github.com/prebid/salesagent/commit/4530f253d24779aa4ef4f0ee3d527d3258bb28f3))
* Publish Docker images on release ([#855](https://github.com/prebid/salesagent/issues/855)) ([47e88e3](https://github.com/prebid/salesagent/commit/47e88e3fb1a35bd396bb656605d69b9a43d7ba41))
* refactor and add integration and e2e tests for delivery metrics webhooks ([3df36de](https://github.com/prebid/salesagent/commit/3df36dedbab6c53de1bcdf4919403aa69ecc9343))
* refactor webhook deliveries ([f1302ba](https://github.com/prebid/salesagent/commit/f1302ba66be517a999d0e00c78bce16046b6aebb))
* Remove Scope3 dependencies - make codebase vendor-neutral ([#668](https://github.com/prebid/salesagent/issues/668)) ([de503bf](https://github.com/prebid/salesagent/commit/de503bfda0e275cfc2273b93b757c47a9cbccd2c))
* Simplify targeting selector to match existing UI patterns ([#679](https://github.com/prebid/salesagent/issues/679)) ([ce76f8e](https://github.com/prebid/salesagent/commit/ce76f8e2ca01070f3f281aa5f9a69d83789af768))
* support application level context ([#735](https://github.com/prebid/salesagent/issues/735)) ([ea6891d](https://github.com/prebid/salesagent/commit/ea6891d8091f2e178330802293859bf93b3838bc))
* Update budget handling to match AdCP v2.2.0 specification ([#635](https://github.com/prebid/salesagent/issues/635)) ([0a9dd4a](https://github.com/prebid/salesagent/commit/0a9dd4a160deca71508aa83e3e8f5b56b5198e14))


### Bug Fixes

* 'Select All' buttons in Create Product page by fixing JS scope ([5f5553a](https://github.com/prebid/salesagent/commit/5f5553a9e68219300f19cbec891bd16d3e9cea1f))
* 'Select All' buttons in Create Product page by fixing JS scope ([6bcca14](https://github.com/prebid/salesagent/commit/6bcca145aaf8711b7176c94e397fe429276d8bc7))
* Achieve 100% mypy compliance in src/ directory - 881 errors to 0 ([#662](https://github.com/prebid/salesagent/issues/662)) ([d7f4711](https://github.com/prebid/salesagent/commit/d7f47112fa0fe221447bd470d4daeb4783f86b75))
* ad unit format button, targeting selector crash, and service account auth ([#723](https://github.com/prebid/salesagent/issues/723)) ([83bd497](https://github.com/prebid/salesagent/commit/83bd497469eaa30eeba28e3960137fc6ebbbe498))
* AdCP responses now exclude None values in JSON serialization ([#642](https://github.com/prebid/salesagent/issues/642)) ([c3fa69a](https://github.com/prebid/salesagent/commit/c3fa69a511db5942ee307dcad6c1fe5cf6b06246))
* AdCP responses now properly omit null/empty optional fields ([#638](https://github.com/prebid/salesagent/issues/638)) ([ab7c4cd](https://github.com/prebid/salesagent/commit/ab7c4cdaed47c3f3ce85de845914051d3a08197d))
* Add /admin prefix to OAuth redirect URI for nginx routing ([#651](https://github.com/prebid/salesagent/issues/651)) ([a95a534](https://github.com/prebid/salesagent/commit/a95a5344d38667d0e4209dff3f7345d637ed8fbe))
* Add content hash verification to prevent meta file noise ([#659](https://github.com/prebid/salesagent/issues/659)) ([20b0a16](https://github.com/prebid/salesagent/commit/20b0a165b7fea7a8da33840806bc03ef612fc32d))
* add e2e tests for get_media_buy_delivery direct request ([1263a81](https://github.com/prebid/salesagent/commit/1263a8141543b72ac10ef0d8235cddb688a75cf7))
* Add logging + fix targeting browser sync button ([#677](https://github.com/prebid/salesagent/issues/677)) ([bdf19cc](https://github.com/prebid/salesagent/commit/bdf19cccfe177429f0420793ee2eae3206eed157))
* Add missing /api/tenant/&lt;tenant_id&gt;/products endpoint ([9dc4bdc](https://github.com/prebid/salesagent/commit/9dc4bdcf3787a40a921d1c5374a2f3da1776c0fb))
* Add missing activity feed and audit logs to manual approval path ([#729](https://github.com/prebid/salesagent/issues/729)) ([114778c](https://github.com/prebid/salesagent/commit/114778c85d009333d30b7640b623a11bd8ee0d6f))
* Add missing adapter_type to SyncJob creation ([fb0fb79](https://github.com/prebid/salesagent/commit/fb0fb7905699503087180af91acf8190c2fa4bfa))
* Add null safety checks for audience.type and audience.segment_type ([#682](https://github.com/prebid/salesagent/issues/682)) ([b8e6e77](https://github.com/prebid/salesagent/commit/b8e6e77a4aea4a2589e7e1fddc73f6346e2729c2))
* add pricing to delivery ([78eab1e](https://github.com/prebid/salesagent/commit/78eab1e05a60e1ac86cdb340c7ec0708078d33bb))
* Add timeout to discover_ad_units to prevent stuck syncs ([56457ad](https://github.com/prebid/salesagent/commit/56457ad07c329064b451869b2e25134a401bb0d3))
* add type field to audience segments API for filtering ([28302f2](https://github.com/prebid/salesagent/commit/28302f27964287bdacee4261d97b4ecc7467de11))
* add type field to audience segments API for filtering ([474df9a](https://github.com/prebid/salesagent/commit/474df9a4545d0ded0873d22303fe8bba4824d59f))
* advertiser creation ([4e9e32d](https://github.com/prebid/salesagent/commit/4e9e32d35e0a65e57c5b1c218a7c38e8dee06a83))
* advertiser creation ([d323477](https://github.com/prebid/salesagent/commit/d323477dc424eef8655a76d5fa43e9c6f3ad644b))
* apply type filter when fetching inventory by IDs ([3fc3ded](https://github.com/prebid/salesagent/commit/3fc3ded211a5137c932fbd20be18b36a35a19e46))
* approval flow ([ee2e90a](https://github.com/prebid/salesagent/commit/ee2e90acfb204478b1c1bcc5c52e07ee97e78cce))
* attempt to fix e2e test in ci ([8c269a8](https://github.com/prebid/salesagent/commit/8c269a8ffa56752365f5ebf113253f5ce6ded7fc))
* Auto-create default principal and improve setup output ([#849](https://github.com/prebid/salesagent/issues/849)) ([0c222f3](https://github.com/prebid/salesagent/commit/0c222f3afdad4bf4358e3987b04d2bd64ce517d7))
* Auto-create user records for authorized emails on tenant login ([#492](https://github.com/prebid/salesagent/issues/492)) ([454eb8f](https://github.com/prebid/salesagent/commit/454eb8ffbb015b63e958f86d17361c0462358b32))
* Check super admin status before signup flow redirect ([#674](https://github.com/prebid/salesagent/issues/674)) ([e5dfb8d](https://github.com/prebid/salesagent/commit/e5dfb8dc4c98bf426f463f01992b31aab9bab3de))
* Clean up smoke tests and resolve warnings ([#629](https://github.com/prebid/salesagent/issues/629)) ([73cbc99](https://github.com/prebid/salesagent/commit/73cbc99d4ed8c8385b0b09b0ce5e43fa7ecc006b))
* Complete /admin prefix handling for all API calls ([#736](https://github.com/prebid/salesagent/issues/736)) ([4c20c9c](https://github.com/prebid/salesagent/commit/4c20c9c6e68d953f1548fe2253338b4d67dc18e1))
* Convert FormatReference to FormatId in MediaPackage reconstruction ([#656](https://github.com/prebid/salesagent/issues/656)) ([7c24705](https://github.com/prebid/salesagent/commit/7c247053d94abbce15331b4df05069636ad1409f))
* Convert summary dict to JSON string in sync completion ([3318ee0](https://github.com/prebid/salesagent/commit/3318ee0bed23bb1a21d2f2cb8870d73d59234dac))
* convert to utc ([bcb54f0](https://github.com/prebid/salesagent/commit/bcb54f01bba60ac6862332942d09ee332387b3a5))
* Correct AdManagerClient signature for service account auth ([#571](https://github.com/prebid/salesagent/issues/571)) ([bcb1686](https://github.com/prebid/salesagent/commit/bcb1686fa8c23492db73a63e87d088f5ae6c6246)), closes [#570](https://github.com/prebid/salesagent/issues/570)
* Correct API field name mismatch in targeting selector widget ([#681](https://github.com/prebid/salesagent/issues/681)) ([9573749](https://github.com/prebid/salesagent/commit/9573749beb05d260b0786479c68b479c85807c56))
* correct creative agent URL typo (creatives → creative) ([#844](https://github.com/prebid/salesagent/issues/844)) ([f29659b](https://github.com/prebid/salesagent/commit/f29659bbe65b2f3e161a95f44749fb89b348390e))
* correct inventory search endpoint and parameters in unified view ([201fd4f](https://github.com/prebid/salesagent/commit/201fd4fdc90ffc6cb572275b64fae03d4dda4b26))
* correct inventory search endpoint and parameters in unified view ([5532adb](https://github.com/prebid/salesagent/commit/5532adb5d2f6e5332aa3db3fb90029aefc0f551e))
* Correct tenant context ordering in update_media_buy ([#773](https://github.com/prebid/salesagent/issues/773)) ([2c2d9b1](https://github.com/prebid/salesagent/commit/2c2d9b171df6db044f652d81a927baff2977e108))
* Create mock properties only for mock adapters ([#854](https://github.com/prebid/salesagent/issues/854)) ([efdcfca](https://github.com/prebid/salesagent/commit/efdcfcad626d61b1b76ef96979d4ed3d8a5ec47a))
* creative agent url check; allow to fallback to /mcp when creating mcp client ([09bc1ac](https://github.com/prebid/salesagent/commit/09bc1ac6782faf1362ba253f23785c842aa771d7))
* creative agent url check; allow to fallback to /mcp when creating mcp client ([6bf221f](https://github.com/prebid/salesagent/commit/6bf221f501fb6f700d2092bf83cca58884deb365))
* creative approval/rejection webhook delivery ([9062449](https://github.com/prebid/salesagent/commit/9062449959bfcca02f1d3377b5f9f8c962917d57))
* Creative management - reject invalid creatives ([#460](https://github.com/prebid/salesagent/issues/460)) ([1540de3](https://github.com/prebid/salesagent/commit/1540de3946f6de9b22fd37e9b08077f006c86894))
* Default publisher_properties to 'all' when not specified ([#759](https://github.com/prebid/salesagent/issues/759)) ([690f2b1](https://github.com/prebid/salesagent/commit/690f2b12274871f3339432a23301f541f93e863e))
* display and save custom targeting keys in product inventory ([#692](https://github.com/prebid/salesagent/issues/692)) ([991656b](https://github.com/prebid/salesagent/commit/991656b31702016d744a6e1bda75674a24b4fee8))
* Docker test cleanup to prevent 100GB+ resource accumulation ([9036cae](https://github.com/prebid/salesagent/commit/9036cae83ccd3d930582cd79f11db629e8b5b4df))
* Docker test cleanup to prevent 100GB+ resource accumulation ([9ed12fd](https://github.com/prebid/salesagent/commit/9ed12fdf33ede9aed33e692894a0ea65387f2d32))
* e2e test context initialization ([0c463a1](https://github.com/prebid/salesagent/commit/0c463a16195a39ccc64ecc526856174f74382ec0))
* e2e test for media buy deliveries webhooks ([64d9529](https://github.com/prebid/salesagent/commit/64d95292edb55ff16ce993cbf20a25468fb4765e))
* edit configuration feature ([fb61f20](https://github.com/prebid/salesagent/commit/fb61f204ba66d64e5a734d81013ba0be4b5a4f7b))
* Enable all 189 integration_v2 tests - achieve 100% coverage goal ([#626](https://github.com/prebid/salesagent/issues/626)) ([6377462](https://github.com/prebid/salesagent/commit/6377462815745643b24d8c40058824261e6d863f))
* enforce brand_manifest_policy in get_products ([#731](https://github.com/prebid/salesagent/issues/731)) ([075e681](https://github.com/prebid/salesagent/commit/075e6811251861849002c557b78ab9ec251eb5d2))
* Ensure Package objects always have valid status ([#755](https://github.com/prebid/salesagent/issues/755)) ([757c0d3](https://github.com/prebid/salesagent/commit/757c0d320141c840a4861bc516b51b6263a44f0e))
* ensure User record creation during OAuth tenant selection ([#701](https://github.com/prebid/salesagent/issues/701)) ([be22ffb](https://github.com/prebid/salesagent/commit/be22ffb675032fe26610fc037b50e32620de7700))
* Exclude null values from list_authorized_properties response ([#647](https://github.com/prebid/salesagent/issues/647)) ([5afb6b5](https://github.com/prebid/salesagent/commit/5afb6b5a0544e117da8ce1a439d40a36eb0fe629))
* existing unit tests ([60a1961](https://github.com/prebid/salesagent/commit/60a1961ec1e1192d1ce85dbcabc6fadc4e409df9))
* fetch inventory by IDs to bypass 500-item API limit ([c1e197e](https://github.com/prebid/salesagent/commit/c1e197eb6d1882c317ef96b13de5d7b4dcf42418))
* fetch specific ad units by ID for placement size extraction ([85f792d](https://github.com/prebid/salesagent/commit/85f792ded5a47a2d1de0cbf351ef1eccbc31b590))
* file lint error ([#625](https://github.com/prebid/salesagent/issues/625)) ([2fec26e](https://github.com/prebid/salesagent/commit/2fec26eaf3cd51faa98100264a80d87c8c437980))
* flush deleted inventory mappings before recreating ([c83e34c](https://github.com/prebid/salesagent/commit/c83e34c8aa1712b0ec4c0f386554595f9f134255))
* GAM adapter ([f4f0df1](https://github.com/prebid/salesagent/commit/f4f0df1bc33edd4d37e1d800ba07a66df6e92c55))
* GAM adpaters and other logic changes including bumping adcp client to 2.5.5 ([8367e0a](https://github.com/prebid/salesagent/commit/8367e0a1f9d52e04ce41f81cb35bfd91c33fbcdc))
* GAM advertiser search and pagination with Select2 UI ([#710](https://github.com/prebid/salesagent/issues/710)) ([792d4ae](https://github.com/prebid/salesagent/commit/792d4ae31a27452e8043ae6b4e9baa493c9e37a5))
* GAM product placements not saving when line_item_type absent ([#691](https://github.com/prebid/salesagent/issues/691)) ([eb66e33](https://github.com/prebid/salesagent/commit/eb66e3313c9dd0fbbdfe8ff7c0b6674463e2bdd2))
* GAM test connection error fix ([78e88ae](https://github.com/prebid/salesagent/commit/78e88aeb4d05bf0ebf852a1ad2494dbc5f1c2404))
* GAM test error fix ([48b07a9](https://github.com/prebid/salesagent/commit/48b07a9c14850ca398c78b3102206b4ba09133f1))
* Handle /admin prefix in login redirects and API calls ([#733](https://github.com/prebid/salesagent/issues/733)) ([15ab582](https://github.com/prebid/salesagent/commit/15ab582e94dfdc7ed5b318bf4d2dec91b517551e))
* Handle CreateMediaBuyError response in approval and main flows ([#745](https://github.com/prebid/salesagent/issues/745)) ([574943b](https://github.com/prebid/salesagent/commit/574943b88ff076fbb0d2b9d932cde49a96e2e497))
* Handle unrestricted agents in property discovery (no property_ids = all properties) ([#750](https://github.com/prebid/salesagent/issues/750)) ([136575b](https://github.com/prebid/salesagent/commit/136575b6dcebaaea0782f9a0edf263126881daa2))
* Implement creative assignment in update_media_buy ([#560](https://github.com/prebid/salesagent/issues/560)) ([99cdcdc](https://github.com/prebid/salesagent/commit/99cdcdc741be6e103e8db3dcefa36854a63facc8))
* implement missing naming template preview logic ([39eafff](https://github.com/prebid/salesagent/commit/39eafffc6803ea51fc539c9c2bd6ed768a43aefa))
* implement missing naming template preview logic ([66fc55d](https://github.com/prebid/salesagent/commit/66fc55d0d646810454b9148128d2159f363b7d19))
* Implement missing update_media_buy field persistence ([#749](https://github.com/prebid/salesagent/issues/749)) ([f67a304](https://github.com/prebid/salesagent/commit/f67a304690067608eda74c796cf2deff4d0448d6))
* Import get_testing_context in list_authorized_properties ([#632](https://github.com/prebid/salesagent/issues/632)) ([6612c7d](https://github.com/prebid/salesagent/commit/6612c7d1870bdcf05b328452c10e44796c35a92c))
* improve creative status handling and dashboard visibility ([#711](https://github.com/prebid/salesagent/issues/711)) ([539e1bb](https://github.com/prebid/salesagent/commit/539e1bbb926c92e390a1a97529db5640b17134d0))
* improve inventory browser UX and fix search lag ([#709](https://github.com/prebid/salesagent/issues/709)) ([0d09f1b](https://github.com/prebid/salesagent/commit/0d09f1bcbc024acc13a7cdab3df2e105ec18a92a))
* include ALL statuses when fetching inventory names for existing products ([2a61600](https://github.com/prebid/salesagent/commit/2a616008f2d903c550e4d3e3e5e5c8fb5271f91d))
* Include service_account_email in adapter_config dict for template ([#517](https://github.com/prebid/salesagent/issues/517)) ([c36aef6](https://github.com/prebid/salesagent/commit/c36aef618c21720e2399dff996fa10f6f7d98bd2))
* increase sync_id length from 50 to 100 ([cd89098](https://github.com/prebid/salesagent/commit/cd890988e0ccc8d570c94c1b8addd818d075e2f2))
* increase sync_id length from 50 to 100 ([6ae87ff](https://github.com/prebid/salesagent/commit/6ae87ff9798ec4050d0ddaf96a1d75fd7a5522dd))
* Integration tests, mypy errors, and AdCP schema compliance ([#633](https://github.com/prebid/salesagent/issues/633)) ([77c4da6](https://github.com/prebid/salesagent/commit/77c4da632b35b806452b89bdafd1bce781699fff))
* Integration tests, mypy errors, and deprecation warnings ([#628](https://github.com/prebid/salesagent/issues/628)) ([be52151](https://github.com/prebid/salesagent/commit/be521514a146ae765c879f7ad3b84d4c9358462e))
* Integration tests, mypy errors, and test infrastructure improvements ([#631](https://github.com/prebid/salesagent/issues/631)) ([ca4c184](https://github.com/prebid/salesagent/commit/ca4c1846d38a95442d1ec7d89710a2a8ffdf5d6d))
* inventory profile save URL and property_mode handling ([40f192a](https://github.com/prebid/salesagent/commit/40f192a8351143d3d92f63a62944032ab0019ac9))
* inventory profile save URL and property_mode handling ([7440350](https://github.com/prebid/salesagent/commit/7440350d323443e3e7a16dc1149b0b19ec1b0f34))
* inventory sync ([d300258](https://github.com/prebid/salesagent/commit/d300258260bd64f7aaaf75f0d1c359380783f153))
* Inventory sync JavaScript errors ([0d2ad1f](https://github.com/prebid/salesagent/commit/0d2ad1ff915a30849534eaf66318518166a49edc))
* inventory sync status now checks GAMInventory table instead of Products ([#708](https://github.com/prebid/salesagent/issues/708)) ([193e87d](https://github.com/prebid/salesagent/commit/193e87d0cf3c4ca0cab1d5edc16911a0def1711b))
* lint errors ([dff427a](https://github.com/prebid/salesagent/commit/dff427a546a52933b9d9a05899b8ccd1abfa3fc6))
* list_tasks query using non-existent WorkflowStep.tenant_id ([#822](https://github.com/prebid/salesagent/issues/822)) ([c17abcb](https://github.com/prebid/salesagent/commit/c17abcb1d2d6a91577f2cf99f4df690131670f8b))
* Load pricing_options when querying products ([#413](https://github.com/prebid/salesagent/issues/413)) ([a87c69a](https://github.com/prebid/salesagent/commit/a87c69aee9568835cd599d3de7754f6c632c696e))
* make media_buy_ids optional in get_media_buy_delivery per AdCP spec ([#704](https://github.com/prebid/salesagent/issues/704)) ([5c69013](https://github.com/prebid/salesagent/commit/5c690131d9d90a59acc47e10954768adf9456cff))
* media buy tests creation ([4045386](https://github.com/prebid/salesagent/commit/4045386a4e5f498f087219197dfc9a266e5176be))
* media buys & creatives ([58c4f45](https://github.com/prebid/salesagent/commit/58c4f45901abfaa3458336c23ec69e5c569efe7d))
* mypy ([77b5ecc](https://github.com/prebid/salesagent/commit/77b5ecc2fd215ba7761dcd9437f1049a497ca3ac))
* nest inventory picker modal to resolve search input focus issue ([a14c47b](https://github.com/prebid/salesagent/commit/a14c47b835252303339eb3d4ca4c2da1060c2e99))
* nest inventory picker modal to resolve search input focus issue ([f888fe9](https://github.com/prebid/salesagent/commit/f888fe93ad6cd7b733e663bb7414204ff9e835d3))
* Normalize agent URL variations for consistent validation ([#497](https://github.com/prebid/salesagent/issues/497)) ([9bef942](https://github.com/prebid/salesagent/commit/9bef94207b271f9436347536c1df4dc5ba9f0f8c))
* parse and apply custom targeting from product forms to GAM line items ([#686](https://github.com/prebid/salesagent/issues/686)) ([a1132ae](https://github.com/prebid/salesagent/commit/a1132aef30c7bdf8fb1ceefee8721217c4f31aef))
* pass DELIVERY_WEBhOOK_INTERVAL when running e2e tests in ci/cd ([07f3eee](https://github.com/prebid/salesagent/commit/07f3eee4ee8b2baa67c1cb55c63df014c7fad1be))
* persist targeting and placement selections in product editor ([#689](https://github.com/prebid/salesagent/issues/689)) ([ebbecf0](https://github.com/prebid/salesagent/commit/ebbecf047e56b3ea6004d5721f23421b029c4363))
* populate custom targeting keys when editing products ([#693](https://github.com/prebid/salesagent/issues/693)) ([88f0b9e](https://github.com/prebid/salesagent/commit/88f0b9ea6df0f1507638d7f46674e7c1dd7b3f45))
* prevent duplicate IDs in placement display after removal ([#696](https://github.com/prebid/salesagent/issues/696)) ([87b0eac](https://github.com/prebid/salesagent/commit/87b0eac31f4f2b788f6c01e4ad6887a2fa30fcf3))
* Prevent duplicate tenant display when user has both domain and email access ([#660](https://github.com/prebid/salesagent/issues/660)) ([92ca049](https://github.com/prebid/salesagent/commit/92ca049e0d34c77d0473430f50129bbbaedc2553))
* product editor bugs - JSON parsing, text color, selection preservation ([#694](https://github.com/prebid/salesagent/issues/694)) ([50765cf](https://github.com/prebid/salesagent/commit/50765cfd83b581a4e7141dd7e837e6a57ff48bae))
* rebase ([581b18b](https://github.com/prebid/salesagent/commit/581b18b4a49bc811329534dcde1f0d3b81ce2f76))
* Reduce skipped tests from 323 to ~97 (70% improvement) ([#669](https://github.com/prebid/salesagent/issues/669)) ([c48f978](https://github.com/prebid/salesagent/commit/c48f978f427d17b3092261d67d823fff18093d61))
* rejection ([79cb754](https://github.com/prebid/salesagent/commit/79cb754c6240dd8370a73642bdf8f6caa5f5aca8))
* remove /a2a suffix from A2A endpoint URLs and add name field to configs ([2b036c6](https://github.com/prebid/salesagent/commit/2b036c6fc44a3316d15e82c0245d70d447b7142c))
* remove /a2a suffix from A2A endpoint URLs and add name field to configs ([13914b8](https://github.com/prebid/salesagent/commit/13914b8584dea3d17c8e751ad7d7db58c2b3e2b2))
* remove 97% of type: ignore comments and fix 169 mypy errors ([#820](https://github.com/prebid/salesagent/issues/820)) ([#823](https://github.com/prebid/salesagent/issues/823)) ([1175c63](https://github.com/prebid/salesagent/commit/1175c631a833fcd1f888bfc98e8949cecad6ece9))
* Remove auto-restart of delivery simulators on server boot ([#646](https://github.com/prebid/salesagent/issues/646)) ([52c2378](https://github.com/prebid/salesagent/commit/52c2378d20620a2ab55f125d6a0f87ead73ccb02))
* remove dead API docs link and fix testing docs path ([#700](https://github.com/prebid/salesagent/issues/700)) ([9fd959e](https://github.com/prebid/salesagent/commit/9fd959eed4c98a9d6ddb7f3fbb5abbba02cc99a7)), closes [#676](https://github.com/prebid/salesagent/issues/676)
* Remove fake media_buy_id from pending/async responses in mock adapter ([#658](https://github.com/prebid/salesagent/issues/658)) ([dc2a2ba](https://github.com/prebid/salesagent/commit/dc2a2ba63dca42e36f0d6b6cae6a9d23c22468cb))
* remove inventory sync requirement for mock adapter ([#719](https://github.com/prebid/salesagent/issues/719)) ([4268b2e](https://github.com/prebid/salesagent/commit/4268b2e9a93a499ec6b03518b8c3c3fd42361568))
* Remove non-existent fields from SyncCreativesResponse ([9bf3da7](https://github.com/prebid/salesagent/commit/9bf3da7b358d55739e9687d50b0a62f0a7d5ce22))
* Remove non-existent fields from SyncCreativesResponse ([453c329](https://github.com/prebid/salesagent/commit/453c329b40899fdcaea9bffc1fc766875a1b963b))
* Remove non-existent impressions field from AdCPPackageUpdate ([#500](https://github.com/prebid/salesagent/issues/500)) ([404c653](https://github.com/prebid/salesagent/commit/404c6539b7a915b1df47ea797bd181c70aac6312))
* Remove non-spec tags field from ListAuthorizedPropertiesResponse ([#643](https://github.com/prebid/salesagent/issues/643)) ([a38b3d7](https://github.com/prebid/salesagent/commit/a38b3d751ecb3bf55983020ec52d08a4fc20053c))
* Remove stale ui-test-assistant MCP server configuration ([#851](https://github.com/prebid/salesagent/issues/851)) ([0e7cf9a](https://github.com/prebid/salesagent/commit/0e7cf9aba2879fe336ff8f1c7f4872e1e70c9f6d))
* remove top-level budget requirement from create_media_buy ([#725](https://github.com/prebid/salesagent/issues/725)) ([4474de3](https://github.com/prebid/salesagent/commit/4474de3d1cf724c6dddc6b0bc77c999015e1acd3))
* Replace progress_data with progress in SyncJob ([f4008f4](https://github.com/prebid/salesagent/commit/f4008f430fddc6acb1822ac9c68875e17bc5c99c))
* require authentication for sync_creatives and update_media_buy ([#721](https://github.com/prebid/salesagent/issues/721)) ([defa383](https://github.com/prebid/salesagent/commit/defa3837a52bede3635a3d1d3f74eb0e84c37972))
* Resolve GAM inventory sync and targeting data loading issues ([#675](https://github.com/prebid/salesagent/issues/675)) ([ca31c6a](https://github.com/prebid/salesagent/commit/ca31c6a6334d0db9afa3beadefdfb5d77429f503))
* Resolve product creation and format URL issues ([#756](https://github.com/prebid/salesagent/issues/756)) ([d99a6f8](https://github.com/prebid/salesagent/commit/d99a6f83416d39864e43193eb5db07a4e6595463))
* Restore accidentally deleted commitizen configuration files ([c92075c](https://github.com/prebid/salesagent/commit/c92075c8c9d2602484cb3153fdbbd5460e4fa0f2))
* Restore brand manifest policy migrations and merge with signals agent ([e30c106](https://github.com/prebid/salesagent/commit/e30c106c9517fa342a06ca0ace829b63780532a9))
* restore unrelative changes ([8c159e6](https://github.com/prebid/salesagent/commit/8c159e659ac7f01e252de4ee8c44654718add4e6))
* Return human-readable text in MCP protocol messages ([#644](https://github.com/prebid/salesagent/issues/644)) ([3bb9bce](https://github.com/prebid/salesagent/commit/3bb9bcedef3d9d19e3564f76847468ced02bf812))
* Route external domains to tenant login instead of signup ([#661](https://github.com/prebid/salesagent/issues/661)) ([b194b83](https://github.com/prebid/salesagent/commit/b194b83757250efce28f07da7496ef681a18a73f))
* sales agent logic ([0a51476](https://github.com/prebid/salesagent/commit/0a51476a9411f7f31d7daa495322b071bda91ca3))
* sanitize tenant ID in GCP service account creation ([b4c3bbc](https://github.com/prebid/salesagent/commit/b4c3bbc7b221d93a5f9ad5fa6495f9ae82dba338))
* sanitize tenant ID in GCP service account creation ([6774587](https://github.com/prebid/salesagent/commit/67745871f9c52700de3ad522ce45e6a415c31e5c))
* Set session role for super admin OAuth login ([#654](https://github.com/prebid/salesagent/issues/654)) ([505b24f](https://github.com/prebid/salesagent/commit/505b24f45a2d9cf573e8726ea011f51cba7a1c27))
* set tenant context before fetching delivery metrics ([1042274](https://github.com/prebid/salesagent/commit/10422746dc85d063615b6a1c67cc96a31734866e))
* Set tenant context when x-adcp-tenant header provides direct tenant_id ([#467](https://github.com/prebid/salesagent/issues/467)) ([20b3f9c](https://github.com/prebid/salesagent/commit/20b3f9c88171643ed8e8f0117029fb94eb63ff41))
* show both name and ID for placements consistently ([#695](https://github.com/prebid/salesagent/issues/695)) ([52caddd](https://github.com/prebid/salesagent/commit/52caddd69f0785fd9cd2a8b7d1c9e742c3766f47))
* signals agent test endpoint async handling ([#718](https://github.com/prebid/salesagent/issues/718)) ([e1c5d72](https://github.com/prebid/salesagent/commit/e1c5d722db002c22d16ad28f6f272b2aafa08359))
* Support ListCreativesRequest convenience fields with adcp 2.9.0 ([#770](https://github.com/prebid/salesagent/issues/770)) ([1bd57f0](https://github.com/prebid/salesagent/commit/1bd57f0fd8179c6fb7eacfea079da60ae06752d7))
* syntax ([af504a6](https://github.com/prebid/salesagent/commit/af504a690ad2ad4da7a660308a089869969a97f6))
* Targeting browser, product page auth, UI repositioning + format conversion tests ([#683](https://github.com/prebid/salesagent/issues/683)) ([d363627](https://github.com/prebid/salesagent/commit/d3636275cbf5b1ac2aae50fa91639b221993a38c))
* targeting keys errors in browser and product pages ([#685](https://github.com/prebid/salesagent/issues/685)) ([7fc3603](https://github.com/prebid/salesagent/commit/7fc3603c63f9d0a870b5b36fd86763bcb277dfb7))
* test ([62c2fe0](https://github.com/prebid/salesagent/commit/62c2fe0bca0fd7416770689929986385f10d52a2))
* test delivery webhook sends for fresh data ([b35457f](https://github.com/prebid/salesagent/commit/b35457f4746eac673d5c64f4d4f7a3fa10501262))
* test scase in test_format_conversion_approval ([3060a24](https://github.com/prebid/salesagent/commit/3060a243664408ee26ef2cb4fcd90638022f3389))
* tests ([5d5347c](https://github.com/prebid/salesagent/commit/5d5347ce8502893a606bfa3778c8ee6d4e541a77))
* tests ([1b1ce8e](https://github.com/prebid/salesagent/commit/1b1ce8e3f29ef0592efe09692ac98e06cdd6c8fb))
* tests ([f70f684](https://github.com/prebid/salesagent/commit/f70f6845447bd920fed134d68d736fa1f818b131))
* tests ([c966e43](https://github.com/prebid/salesagent/commit/c966e43d21987bae837bb5eac19c52ee95122f54))
* try to pass delivery interval through docker-compose.override.yml for e2e tests ([c830255](https://github.com/prebid/salesagent/commit/c83025543430ebefab6260b8000a57c8f7cd39fd))
* types ([d545f14](https://github.com/prebid/salesagent/commit/d545f14bf8cb165b8de0617f24360571aceff09a))
* typo in integration test ([d09125e](https://github.com/prebid/salesagent/commit/d09125eeec4c5e39c8010b67a781162d37f727a3))
* Unskip 3 integration tests and reduce mypy errors by 330 ([#627](https://github.com/prebid/salesagent/issues/627)) ([37cc165](https://github.com/prebid/salesagent/commit/37cc1656a3ffd192dd127d68aff7cc1194b86bed))
* Update DNS widget to use A record pointing to Approximated proxy IP ([#636](https://github.com/prebid/salesagent/issues/636)) ([3291ae6](https://github.com/prebid/salesagent/commit/3291ae684174cc8d2d6de4188a384fc18b9ddeb2))
* Update tenant selector template to work with dictionary objects ([#652](https://github.com/prebid/salesagent/issues/652)) ([aa612a3](https://github.com/prebid/salesagent/commit/aa612a35aae011f638ed906ac2c71b0a50d3757d))
* Use content-based hashing for schema sync to avoid metadata noise ([#649](https://github.com/prebid/salesagent/issues/649)) ([5625955](https://github.com/prebid/salesagent/commit/5625955d913bb6ea4264c04d0ba9d4767f9a57fd))
* use correct field name inventory_metadata in IDs path ([4e7d7a2](https://github.com/prebid/salesagent/commit/4e7d7a2344d2553e9396ff53de7031fcf7e9873b))
* Use SQLAlchemy event listener for statement_timeout with PgBouncer ([#641](https://github.com/prebid/salesagent/issues/641)) ([bde8186](https://github.com/prebid/salesagent/commit/bde8186e1d182cd0279b1e0c772fb79fa09654ea))
* wrap service account credentials with GoogleCredentialsClient ([#727](https://github.com/prebid/salesagent/issues/727)) ([9d21709](https://github.com/prebid/salesagent/commit/9d2170948c9efd844b4f1a7ef658935860947351))


### Documentation

* clarify GAM setup with three clear paths and environment validation ([#847](https://github.com/prebid/salesagent/issues/847)) ([6a2e951](https://github.com/prebid/salesagent/commit/6a2e95143bc736795df1bd83a87e421024d182d3))
* document PYTHONPATH requirement for Docker hot reload ([#846](https://github.com/prebid/salesagent/issues/846)) ([03878f4](https://github.com/prebid/salesagent/commit/03878f46de5132430e561f032edbd7070d3dbe5c))

## [Unreleased]

### Added
- Changeset system for automated version management
- CI workflows to enforce changeset requirements on PRs
- Automated version bump PR creation when changesets are merged

## [0.1.0] - 2025-01-29

Initial release of the Prebid Sales Agent reference implementation.

### Added
- MCP server implementation with AdCP v2.3 support
- A2A (Agent-to-Agent) protocol support
- Multi-tenant architecture with PostgreSQL
- Google Ad Manager (GAM) adapter
- Mock ad server adapter for testing
- Admin UI with Google OAuth authentication
- Comprehensive testing backend with dry-run support
- Real-time activity dashboard with SSE
- Workflow management system
- Creative management and approval workflows
- Audit logging
- Docker deployment support
- Extensive documentation

[Unreleased]: https://github.com/prebid/salesagent/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/prebid/salesagent/releases/tag/v0.1.0
