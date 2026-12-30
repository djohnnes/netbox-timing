# Tutorial: plan the timing of a small mobile site

You will plan a radio unit that gets its time through a router from two grandmasters. At the end you see its time-error budget and what happens when a grandmaster fails.

```text
gm-north  ──  agg-router  ──  radio-unit
gm-south  ──┘  (fallback)
```

| | |
| --- | --- |
| **You need** | the installed plugin and a superuser, or a user who may view, add, change and delete timing objects, devices, interfaces, sites, device roles, device types and manufacturers |
| **You type** | only the four devices and what they need; the rows of the plan are pasted as CSV |
| **Terms** | A *grandmaster* is a clock with its own reference, such as GNSS. A *boundary clock* takes time from it and passes it on. The *budget* is the time error that may add up on the way. *Holdover* means that a clock has lost its source and runs on its own. |
| **Short names** | T-GM: grandmaster. T-BC: boundary clock. T-TSC: the clock at the end of the chain. PRTC-B: a precise time reference, for example a GNSS receiver. Performance class B: how much time error a clock may add. |

![The finished timing tree with four clocks](images/tutorial-result.png)

## Before you start

The plugin plans with devices that exist in NetBox. Create these four, or use your own and change the names below. No other device in NetBox may have one of these names, because the import finds a device by its name.

| Device | Interfaces |
| --- | --- |
| `gm-north` | `eth1` |
| `gm-south` | `eth1` |
| `agg-router` | `eth1`, `eth2`, `eth3` |
| `radio-unit` | `eth0` |

For a new device NetBox also asks for a site, a device role and a device type, and the type needs a manufacturer. Any will do. If you create new ones, use names that you find again, for example `Tutorial`.

To add the interfaces, open the device and click **Add Components > Interfaces**. Enter the name, choose an Ethernet type, for example SFP (1GE), and click **Create**. The name `eth[1-3]` creates all three interfaces of `agg-router` at once.

## Step 1: Add the timing domain

Open **Network timing > Timing domains**, click **Import** and paste:

```csv
name,profile,domain_number,transport,delay_mechanism,network_limit_ns,dynamic_allowance_ns
Tutorial site,g8275-1,24,ethernet,e2e,1100,200
```

Click **Submit**.

![Import form with the CSV row of the timing domain](images/tutorial-1.png)

**You should see:** the domain `Tutorial site` with the profile G.8275.1.

## Step 2: Add the four clocks

Open **Network timing > Clocks**, click **Import** and paste:

```csv
domain,device,status,role,primary_reference,performance_class
Tutorial site,gm-north,planned,t-gm,prtc-b,
Tutorial site,gm-south,planned,t-gm,prtc-b,
Tutorial site,agg-router,planned,t-bc,,B
Tutorial site,radio-unit,planned,t-tsc,,B
```

![Import form with four clocks](images/tutorial-2.png)

**You should see:** four clocks with the status Planned. Click the number in the column **ID** of `agg-router`: under **PTP attributes** you see the clock class and the priorities that the plugin has filled in for the profile.

## Step 3: Add the ports

Open **Network timing > Ports**, click **Import** and paste. `master_only` is `true` where a port only gives time and never receives it.

```csv
domain,device,interface,master_only,synce_enabled
Tutorial site,gm-north,eth1,true,true
Tutorial site,gm-south,eth1,true,true
Tutorial site,agg-router,eth1,false,true
Tutorial site,agg-router,eth2,false,true
Tutorial site,agg-router,eth3,true,true
Tutorial site,radio-unit,eth0,false,true
```

![Import form with six ports](images/tutorial-3.png)

**You should see:** six ports.

## Step 4: Say who takes time from whom

Open **Network timing > Sources**, click **Import** and paste. Rank 1 is the primary source, rank 2 the fallback.

```csv
domain,device,rank,interface,upstream_device,upstream_interface,link_time_error_ns
Tutorial site,agg-router,1,eth1,gm-north,eth1,10
Tutorial site,agg-router,2,eth2,gm-south,eth1,10
Tutorial site,radio-unit,1,eth0,agg-router,eth3,10
```

![Import form with three sources](images/tutorial-4.png)

**You should see:** three sources.

## Step 5: Activate the plan

Open the domain `Tutorial site` and click **Activate**. Leave all four clocks chosen and click **Activate** below the list.

![The four planned clocks, all chosen for activation](images/tutorial-5.png)

**You should see:** the message `4 clocks are now active.`

## Step 6: Read the timing tree

Open the tab **Timing tree**.

**You should see:** `agg-router` below `gm-north`, and `radio-unit` below `agg-router`. Each clock has the badge **Within budget**, the sum of its time error and what remains.

Below the tree are warnings, and they are expected here:

- **Equal grandmasters:** both grandmasters have the same quality values, so the clocks themselves prefer neither. In this example that is intended.
- **Hop not judged**, in grey: the plugin cannot judge the path, because the example devices have no cables in NetBox.

## Step 7: Let a grandmaster fail

Open the tab **Failure question**, choose `gm-north` under **Failed clock** and click **Show the effect**. Nothing is changed by the question.

![Answer to the failure of gm-north](images/tutorial-7.png)

**You should see:** `agg-router` under **Move to a fallback**, now fed by `gm-south`. `radio-unit` keeps its primary source, because its router still has time.

Now ask the same for `agg-router`.

![Answer to the failure of agg-router: the radio unit goes into holdover](images/tutorial-7b.png)

**You should see:** `radio-unit` under **Go into holdover**. That is the weak point of this small plan: the radio unit has no second source.

## Clean up

1. Open **Network timing > Clocks**. On the tab **Filters** choose `Tutorial site` under **Domain** and click **Search**. Tick the four clocks, click **Edit Selected**, set **Status** to Planned and click **Apply**.
2. Open **Sources**, then **Ports**, then **Clocks**. In each list filter by the domain in the same way, tick the rows, click **Delete Selected** and confirm. Then delete the domain `Tutorial site`.
3. If you created the four devices for this tutorial, delete them; their interfaces go with them. Then delete what you made for them, in this order: the site, the device role, the device type and the manufacturer.

## Next

- Bring in your own network: [CSV import and export](csv.md)
- Understand the numbers: [Budget and warnings](budget-and-warnings.md)
- Compare plan and network: [Drift check](drift.md)
